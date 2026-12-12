"""``browser.local_network_access``: Kiro's Chromium may reach private-network addresses.

Chromium's Local Network Access check makes a page in the public address space ask
for the ``local-network`` permission before it may fetch a private address (10.x,
172.16/12, 192.168.x), and for ``loopback-network`` before it may fetch 127.0.0.1 or
localhost. A headless browser has no prompt to answer, so both read as denied and
every such request fails: a public page whose API resolves to a private address
cannot load at all.

With the setting on (the default), the gateway grants ``local-network`` for every
origin (``Browser.setPermission`` with no ``origin``) at each start of Kiro's
Chromium and in each per-chat browser context it creates. ``loopback-network`` is
never granted, so a page still cannot reach the gateway or any other loopback
service. Every IPv4 link-local address and every other address ``host_vet`` treats
as cloud metadata (:data:`METADATA_RANGES`; Chromium would otherwise class them
as local network) is classed as loopback at every launch
(:data:`METADATA_LAUNCH_ARGS`), so the grant never opens the metadata and
container-credential services either. The person's own Chrome or Edge is never
changed: it has its own prompt and its own choices.

The value is read when it is used (browser start, new context), so a change takes
effect at the next browser start. A config that cannot be read grants nothing: the
supervisor's reader marks a file that is present but did not read whole
(:data:`CONFIG_UNREADABLE`), so an operator's saved off is never replaced by the
default. Each grant writes one SEL row.
"""

from __future__ import annotations

import asyncio
import ipaddress
import logging
from collections.abc import Callable, Mapping
from typing import TYPE_CHECKING, Any

from kiro_crew.browser_harness.host_vet import _METADATA

if TYPE_CHECKING:
    from kiro_crew.browser_harness.relay import CdpRelay

logger = logging.getLogger(__name__)

#: The Chromium permission name that covers private (not loopback) addresses.
LOCAL_NETWORK_PERMISSION = "local-network"
#: The only browser kind the grant is ever sent to.
_KIRO_CHROMIUM = "kiro_chromium"
#: Set in the ``browser`` section the supervisor's reader returns when a config file
#: is present but did not read whole: its defaults are not the operator's choice.
CONFIG_UNREADABLE = "_config_unreadable"
#: Every IPv4 link-local address, where clouds serve instance metadata and container
#: credentials (169.254.169.254, AWS ECS 169.254.170.2, Tencent 169.254.0.23, ...).
#: The whole range, any port. IPv6 link-local stays open, as ``host_vet`` keeps it:
#: no cloud serves metadata there, and LAN devices answer mDNS names with it.
LINK_LOCAL_RANGES: tuple[str, ...] = ("169.254.0.0/16",)
#: Metadata addresses outside link-local: ``host_vet``'s list (AWS IPv6, Alibaba
#: Cloud, GCP IPv6) plus AWS EKS Pod Identity's IPv6 endpoint. ``host_vet`` owns the
#: shared addresses; this module adds only what it lacks.
_EXTRA_METADATA = frozenset({ipaddress.ip_address("fd00:ec2::23")})
#: Where an IPv4 address can also be reached as IPv6, as ``host_vet`` judges it: the
#: IPv4-mapped prefix and the NAT64 well-known prefix.
_IPV4_IN_IPV6 = (ipaddress.ip_network("::ffff:0:0/96"), ipaddress.ip_network("64:ff9b::/96"))


def _metadata_networks() -> list[ipaddress.IPv4Network | ipaddress.IPv6Network]:
    """The ranges above and each metadata address, plus every IPv4 one in IPv6 form.

    Chromium matches an override against the connection's own address family, so
    ``169.254.0.0/16`` does not cover ``[::ffff:169.254.169.254]``: each IPv4 range
    is also listed under the mapped and NAT64 prefixes.
    """
    nets: list[ipaddress.IPv4Network | ipaddress.IPv6Network] = [
        ipaddress.ip_network(r) for r in LINK_LOCAL_RANGES
    ]
    nets += [ipaddress.ip_network(a) for a in sorted(_METADATA | _EXTRA_METADATA, key=str)]
    for net in [n for n in nets if isinstance(n, ipaddress.IPv4Network)]:
        for prefix in _IPV4_IN_IPV6:
            base = int(prefix.network_address) | int(net.network_address)
            nets.append(ipaddress.IPv6Network((base, 96 + net.prefixlen)))
    return nets


def _switch_entry(net: ipaddress.IPv4Network | ipaddress.IPv6Network) -> str:
    """One range as Chromium's switch reads it: an IPv6 address in brackets.

    Chromium ignores an unbracketed IPv6 entry (``fd00:ec2::254/128``) without an
    error; only ``[fd00:ec2::254]/128`` takes effect.
    """
    if isinstance(net, ipaddress.IPv6Network):
        return f"[{net.network_address}]/{net.prefixlen}"
    return str(net)


#: What the ``local-network`` grant must never open, in the switch's own syntax.
METADATA_RANGES: tuple[str, ...] = tuple(_switch_entry(n) for n in _metadata_networks())
#: Chromium classes each metadata endpoint as LOOPBACK, so a page needs the
#: ``loopback-network`` permission to reach it, which is never granted. The class is
#: decided on the address the connection goes to, so a hostname that resolves there
#: is refused as well. Passed at every launch of Kiro's Chromium, setting on or off.
METADATA_LAUNCH_ARGS: tuple[str, ...] = (
    "--ip-address-space-overrides=" + ",".join(f"{r}=loopback" for r in METADATA_RANGES),
)


def enabled(section: Mapping[str, Any]) -> bool:
    """``browser.local_network_access`` of the ``browser`` *section*; absent means on.

    A section read from a config file that did not read whole answers ``False``.
    """
    if section.get(CONFIG_UNREADABLE):
        return False
    return section.get("local_network_access", True) is True


async def grant_if_on(
    relay: CdpRelay,
    browser_kind: str,
    config_reader: Callable[[], Mapping[str, Any]],
    context: str,
) -> bool:
    """Grant ``local-network`` to every origin in *context* (``""`` = the default one).

    Only on Kiro's Chromium and only with the setting on. Returns whether it was
    granted. Never raises for a refused grant (a browser build that does not know
    the permission keeps its own default, as before); a closed relay still raises.
    """
    if browser_kind != _KIRO_CHROMIUM:
        return False
    try:
        section = await asyncio.to_thread(config_reader)
    except Exception:  # noqa: BLE001 - an unreadable config grants nothing
        logger.warning("browser: browser.local_network_access could not be read; not granted")
        return False
    if not enabled(section):
        return False
    from kiro_crew.browser_harness.relay import CdpError

    params: dict[str, object] = {
        "permission": {"name": LOCAL_NETWORK_PERMISSION},
        "setting": "granted",
    }
    if context:
        params["browserContextId"] = context
    try:
        await relay.send("Browser.setPermission", params)
    except (CdpError, asyncio.TimeoutError) as exc:
        logger.info("browser: the local-network grant was refused (%s); left as it was", exc)
        return False
    _audit_grant(context)
    return True


def _audit_grant(context: str) -> None:
    """One SEL row per grant: which context, and that it covers every origin."""
    try:
        from kiro_crew.sel import sel

        sel().log_api_access(
            caller="gateway",
            operation="browser_harness.local_network_granted",
            outcome="applied",
            source="browser_api",
            resources=(
                f"permission={LOCAL_NETWORK_PERMISSION} scope=all_origins "
                f"context={'per_chat' if context else 'default'}"
            ),
        )
    except Exception:  # noqa: BLE001 - an audit failure never stops the browser
        logger.warning("browser: SEL write for the local-network grant failed", exc_info=True)
