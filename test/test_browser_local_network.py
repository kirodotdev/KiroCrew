"""``browser.local_network_access``: Kiro's Chromium grants ``local-network``, never loopback.

Pinned here: the grant is ``Browser.setPermission`` for ``local-network`` with no
origin (every origin), sent at a browser start and into each new per-chat context;
``loopback-network`` is never granted; the setting off, the person's own browser
and an unreadable config grant nothing; a refused grant does not fail the start.
"""

from __future__ import annotations

import ipaddress
import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from named_cases_helpers import named_cases

from kiro_crew.browser_harness import discover
from kiro_crew.browser_harness import install as harness_install
from kiro_crew.browser_harness import local_network
from kiro_crew.browser_harness import supervisor as sup_mod
from kiro_crew.browser_harness.relay import CdpError, CdpRelay
from kiro_crew.browser_harness.supervisor import HarnessSupervisor
from kiro_crew.config.sections_browser import BrowserConfig


class _Relay:
    """Records every relay-owned CDP request; *refuse* answers them with a CDP error."""

    def __init__(self, refuse: bool = False) -> None:
        self.sent: list[tuple[str, dict[str, Any]]] = []
        self.refuse = refuse

    async def send(self, method: str, params: dict[str, Any] | None = None, *_a: Any, **_k: Any):
        self.sent.append((method, dict(params or {})))
        if self.refuse:
            raise CdpError(method, {"code": -32602, "message": "Unknown permission"})
        return {}


def _grants(sent: list[tuple[str, dict[str, Any]]]) -> list[dict[str, Any]]:
    return [p for m, p in sent if m == "Browser.setPermission"]


def _no_loopback_grant(sent: list[tuple[str, dict[str, Any]]]) -> None:
    for method, params in sent:
        assert "loopback" not in repr(params), (method, params)
        assert method != "Browser.grantPermissions", params


# --- the grant itself ---------------------------------------------------------


@pytest.mark.asyncio
async def test_the_grant_is_local_network_for_every_origin_in_the_default_context() -> None:
    relay = _Relay()
    assert await local_network.grant_if_on(relay, "kiro_chromium", lambda: {}, "") is True  # type: ignore[arg-type]
    assert _grants(relay.sent) == [
        {"permission": {"name": "local-network"}, "setting": "granted"},
    ]
    # No origin: an arbitrary public origin is covered, not only some domains.
    assert "origin" not in _grants(relay.sent)[0]
    _no_loopback_grant(relay.sent)


@pytest.mark.asyncio
async def test_a_per_chat_context_gets_its_own_grant() -> None:
    relay = _Relay()
    await local_network.grant_if_on(relay, "kiro_chromium", lambda: {}, "CTX-1")  # type: ignore[arg-type]
    assert _grants(relay.sent) == [
        {
            "permission": {"name": "local-network"},
            "setting": "granted",
            "browserContextId": "CTX-1",
        }
    ]
    _no_loopback_grant(relay.sent)


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", ["user_chrome", "user_edge"])
async def test_the_persons_own_browser_is_never_changed(kind: str) -> None:
    relay = _Relay()
    assert await local_network.grant_if_on(relay, kind, lambda: {}, "") is False  # type: ignore[arg-type]
    assert relay.sent == []


@pytest.mark.asyncio
async def test_the_setting_off_grants_nothing() -> None:
    relay = _Relay()
    reader = lambda: {"local_network_access": False}  # noqa: E731
    assert await local_network.grant_if_on(relay, "kiro_chromium", reader, "") is False  # type: ignore[arg-type]
    assert relay.sent == []


@pytest.mark.asyncio
async def test_an_unreadable_config_grants_nothing() -> None:
    def _broken() -> dict[str, Any]:
        raise OSError("config.json unreadable")

    relay = _Relay()
    assert await local_network.grant_if_on(relay, "kiro_chromium", _broken, "") is False  # type: ignore[arg-type]
    assert relay.sent == []


@pytest.mark.asyncio
async def test_a_refused_grant_is_not_an_error() -> None:
    relay = _Relay(refuse=True)
    assert await local_network.grant_if_on(relay, "kiro_chromium", lambda: {}, "") is False  # type: ignore[arg-type]
    assert len(_grants(relay.sent)) == 1


@pytest.mark.asyncio
async def test_a_config_that_did_not_read_whole_grants_nothing() -> None:
    # The operator's saved off must not be replaced by the default when the file is
    # present but unreadable: the supervisor's reader marks that section.
    relay = _Relay()

    def reader() -> dict[str, Any]:
        return {local_network.CONFIG_UNREADABLE: True, "local_network_access": True}

    assert await local_network.grant_if_on(relay, "kiro_chromium", reader, "") is False  # type: ignore[arg-type]
    assert relay.sent == []


def test_the_supervisor_reader_marks_a_config_that_did_not_read_whole(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from kiro_crew.config import loader as config_loader

    monkeypatch.setattr(config_loader, "config_path", lambda: tmp_path / "config.json")
    monkeypatch.setattr(config_loader, "config_dir", lambda: tmp_path)
    monkeypatch.setattr(config_loader, "config_local_path", lambda: tmp_path / "config.local.json")
    (tmp_path / "config.json").write_text(
        json.dumps({"browser": {"local_network_access": False}}), encoding="utf-8"
    )
    assert local_network.enabled(sup_mod._default_config_reader()) is False
    (tmp_path / "config.json").write_text("{ not json", encoding="utf-8")
    section = sup_mod._default_config_reader()
    assert section.get(local_network.CONFIG_UNREADABLE) is True
    assert local_network.enabled(section) is False


@pytest.mark.asyncio
async def test_each_grant_writes_one_audit_row(monkeypatch: pytest.MonkeyPatch) -> None:
    import kiro_crew.sel as sel_module

    rows: list[dict[str, Any]] = []
    monkeypatch.setattr(
        sel_module, "sel", lambda: SimpleNamespace(log_api_access=lambda **kw: rows.append(kw))
    )
    await local_network.grant_if_on(_Relay(), "kiro_chromium", lambda: {}, "")  # type: ignore[arg-type]
    await local_network.grant_if_on(_Relay(), "kiro_chromium", lambda: {}, "CTX-1")  # type: ignore[arg-type]
    await local_network.grant_if_on(_Relay(refuse=True), "kiro_chromium", lambda: {}, "")  # type: ignore[arg-type]
    assert [(r["operation"], r["resources"]) for r in rows] == [
        (
            "browser_harness.local_network_granted",
            "permission=local-network scope=all_origins context=default",
        ),
        (
            "browser_harness.local_network_granted",
            "permission=local-network scope=all_origins context=per_chat",
        ),
    ]


# --- the metadata endpoints ---------------------------------------------------


def test_the_metadata_endpoints_are_classed_loopback_and_nothing_else_is() -> None:
    (arg,) = local_network.METADATA_LAUNCH_ARGS
    flag, _, value = arg.partition("=")
    assert flag == "--ip-address-space-overrides"
    entries = [e.partition("=") for e in value.split(",")]
    assert entries and all(space == "loopback" for _, _, space in entries)
    ranges = [_parse_entry(r) for r, _, _ in entries]
    # Only metadata moves: no private range a page needs (10.x, 172.16/12,
    # 192.168.x) is ever re-classed, so the grant still opens them.
    for net in ranges:
        for page in _PAGE_RANGES:
            assert not net.overlaps(ipaddress.ip_network(page)), net


def test_every_ipv6_entry_is_bracketed() -> None:
    # Chromium silently ignores an unbracketed IPv6 entry; only `[addr]/len` applies.
    v6 = [r for r in local_network.METADATA_RANGES if ":" in r]
    assert v6
    for entry in v6:
        assert entry.startswith("[") and "]/" in entry, entry


#: The private ranges pages reach through the grant; none may be re-classed.
_PAGE_RANGES = ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16")


def _parse_entry(entry: str) -> ipaddress.IPv4Network | ipaddress.IPv6Network:
    address, _, length = entry.partition("/")
    return ipaddress.ip_network(f"{address.strip('[]')}/{length}")


def _refused_to_pages(address: str) -> bool:
    ip = ipaddress.ip_address(address)
    return any(ip in _parse_entry(r) for r in local_network.METADATA_RANGES)


@pytest.mark.parametrize(
    "address",
    [
        "169.254.169.254",  # AWS, Azure, GCP, Oracle metadata
        "169.254.170.2",  # AWS ECS credentials
        "169.254.170.23",  # AWS EKS Pod Identity
        "169.254.0.23",  # Tencent Cloud metadata
        "169.254.0.1",
        "169.254.255.254",
        "fd00:ec2::23",  # AWS EKS Pod Identity, IPv6
        *named_cases(
            "test_every_ipv6_spelling_of_an_ipv4_metadata_address_is_refused",
            "address",
            [
                "::ffff:169.254.169.254",  # IPv4-mapped spelling of the metadata address
                "::ffff:169.254.170.2",
                "64:ff9b::a9fe:a9fe",  # NAT64 spelling of 169.254.169.254
                "::ffff:100.100.100.200",
                "64:ff9b::6464:64c8",
            ],
        ),
    ],
)
def test_every_link_local_and_metadata_address_is_refused_to_pages(address: str) -> None:
    assert _refused_to_pages(address)


def test_every_address_host_vet_calls_metadata_or_link_local_is_refused_to_pages() -> None:
    # host_vet refuses these for agent navigation; a page's own fetch must not
    # reach them through the grant either. Derived from host_vet itself, so a
    # metadata address added there is refused to pages too.
    from kiro_crew.browser_harness import host_vet

    assert host_vet._METADATA
    for ip in host_vet._METADATA:
        assert _refused_to_pages(str(ip)), ip
    # Every IPv4 link-local address host_vet calls inward is refused to pages too.
    for probe in ("169.254.0.23", "169.254.169.254", "169.254.255.254"):
        assert host_vet._answer_is_inward(probe), probe
        assert _refused_to_pages(probe), probe


# IPv6 link-local (fe80::/10) stays open, as host_vet keeps it: LAN devices
# answer mDNS names with it and no cloud serves metadata there.
@pytest.mark.parametrize(
    "address", ["10.2.5.91", "172.16.0.1", "192.168.1.10", "100.64.0.1", "fe80::1"]
)
def test_private_addresses_pages_need_stay_open(address: str) -> None:
    assert not _refused_to_pages(address)


# --- the setting --------------------------------------------------------------


def test_the_setting_is_on_by_default_and_reads_a_saved_off() -> None:
    assert BrowserConfig().local_network_access is True
    assert BrowserConfig.from_raw({}).local_network_access is True
    assert BrowserConfig.from_raw({"local_network_access": False}).local_network_access is False

    # A hand-written spelling is honoured, and a value nobody can read is off:
    # an unreadable value must never widen what pages reach.
    for off in ("false", "no", "off", "0", 0, None, "maybe", [], {}):
        assert (
            BrowserConfig.from_raw({"local_network_access": off}).local_network_access is False
        ), off
    for on in ("true", "yes", "on", "1"):
        assert BrowserConfig.from_raw({"local_network_access": on}).local_network_access is True, on


# --- the supervisor sends it --------------------------------------------------


class _StopStart(Exception):
    """Raised by the stubbed credential apply: the start stops right after the grant."""


@pytest.fixture
def started_relay(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> list[Any]:
    """Every relay-owned CDP request a Kiro's Chromium start sends before credentials."""
    sent: list[Any] = []
    monkeypatch.setattr(
        harness_install,
        "install_state",
        lambda home: SimpleNamespace(installed=True, python=tmp_path / "python"),
    )
    monkeypatch.setattr(HarnessSupervisor, "runtime_dir", lambda self: tmp_path)
    choice = discover.BrowserChoice("kiro_chromium", None, True, tmp_path)
    monkeypatch.setattr(HarnessSupervisor, "_choose", lambda self, state: choice)

    async def _launch(
        self: Any, _choice: Any, _state: Any, _names: Any = frozenset()
    ) -> tuple[None, str]:
        return None, "ws://127.0.0.1:1/devtools/browser/x"

    async def _relay_start(self: Any, upstream: Any, check: Any = None) -> str:
        return "http://127.0.0.1:1"

    async def _send(self: Any, method: str, params: Any = None, *_a: Any, **_k: Any) -> dict:
        sent.append((method, dict(params or {})))
        return {}

    async def _stop_here(self: Any, *_a: Any, **_k: Any) -> None:
        raise _StopStart()

    async def _abandon(self: Any, *_a: Any, **_k: Any) -> None:
        return None

    monkeypatch.setattr(HarnessSupervisor, "_launch_chromium", _launch)
    monkeypatch.setattr(sup_mod.CdpRelay, "start", _relay_start)
    monkeypatch.setattr(sup_mod.CdpRelay, "send", _send)
    monkeypatch.setattr(HarnessSupervisor, "_apply_credentials", _stop_here)
    monkeypatch.setattr(HarnessSupervisor, "_abandon_start", _abandon)
    return sent


@pytest.mark.asyncio
async def test_a_kiro_chromium_start_grants_local_network(tmp_path, started_relay) -> None:
    sup = HarnessSupervisor(tmp_path, config_reader=lambda: {"local_network_access": True})
    with pytest.raises(_StopStart):
        await sup.ensure()
    assert _grants(started_relay) == [
        {"permission": {"name": "local-network"}, "setting": "granted"},
    ]
    _no_loopback_grant(started_relay)


@pytest.mark.asyncio
async def test_a_kiro_chromium_start_with_the_setting_off_grants_nothing(
    tmp_path, started_relay
) -> None:
    sup = HarnessSupervisor(tmp_path, config_reader=lambda: {"local_network_access": False})
    with pytest.raises(_StopStart):
        await sup.ensure()
    assert _grants(started_relay) == []


@pytest.mark.asyncio
async def test_a_new_chat_context_is_granted_before_it_is_seeded(tmp_path, monkeypatch) -> None:
    relay = CdpRelay()
    order: list[str] = []

    async def _send(self: Any, method: str, params: Any = None, *_a: Any, **_k: Any) -> dict:
        order.append(f"{method}:{(params or {}).get('browserContextId', '')}")
        return {}

    async def _seed(self: Any, *_a: Any, **_k: Any) -> Any:
        order.append("seed")
        return SimpleNamespace()

    monkeypatch.setattr(CdpRelay, "send", _send)
    monkeypatch.setattr(HarnessSupervisor, "_seed", _seed)
    monkeypatch.setattr(HarnessSupervisor, "_provider", lambda self: None)
    monkeypatch.setattr(sup_mod, "_audit_injection", lambda *a, **k: None)
    sup = HarnessSupervisor(tmp_path, config_reader=lambda: {})
    choice = discover.BrowserChoice("kiro_chromium", None, True, tmp_path)
    sup._handle = SimpleNamespace(choice=choice, relay=relay)  # type: ignore[assignment]
    await sup.seed_context(relay, "CTX-7")
    assert order == ["Browser.setPermission:CTX-7", "seed"]
