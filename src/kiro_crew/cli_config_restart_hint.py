"""What a running gateway does about the settings a ``kirocrew config`` write moved.

A key marked ``restart=True`` waits for a gateway restart, so the CLI names it with the
restart command. A key that restarts one part alone (``component_restart.restarts_part``)
needs no restart, and its part restarts as soon as the watcher reloads; the CLI names
that part and what restarting it interrupts, the facts a ``setting.change`` card shows
(``component_restart.part_restart_rows``). Every other key applies in place and is not
named. A key whose part's restarter applies it in place (``Part.in_place``) is not
named either. ``channel_servers.servers`` applies live except with Slack over the relay,
where the saved config makes it wait for a gateway restart, and it is named so then.
``config set`` (a key or a ``--file`` document, the restore paths included) and
``config defaults --adopt`` print through here.
"""

from __future__ import annotations

from collections.abc import Iterable


def names_a_restart(key: str) -> bool:
    """Whether a moved *key* waits for a gateway restart or restarts one part alone."""
    # Imported here: the schema builds the full registry at import time, which the
    # other config actions never need.
    from kiro_crew.config.component_restart import restarts_part
    from kiro_crew.config.schema import requires_restart

    return requires_restart(key) or restarts_part(key) is not None or waits_over_relay(key)


def waits_over_relay(key: str) -> bool:
    """Whether *key* is a ``channel_servers.servers`` change the saved Slack relay holds."""
    from kiro_crew.channel_host.live_apply import SERVERS, servers_wait_for_a_restart

    if key != SERVERS and not key.startswith(SERVERS + "."):
        return False
    from kiro_crew.config.loader import KiroCrewConfig

    try:
        return servers_wait_for_a_restart(KiroCrewConfig.load())
    except Exception:  # noqa: BLE001 - a hint never fails the write it follows
        return False


def restart_notice(keys: Iterable[str], *, command: bool = True) -> list[str]:
    """The lines naming what a running gateway restarts for the moved *keys*.

    *command* ends the gateway line with the command that restarts it.
    """
    from kiro_crew.config.component_restart import restarts_part
    from kiro_crew.config.schema import requires_restart

    gateway: list[str] = []
    relay: list[str] = []
    parts: dict[str, list[str]] = {}
    interrupts: dict[str, str] = {}
    for key in keys:
        part = None if requires_restart(key) else restarts_part(key)
        if part is None:
            if requires_restart(key) and key not in gateway:
                gateway.append(key)
            elif not requires_restart(key) and key not in relay and waits_over_relay(key):
                relay.append(key)
            continue
        named = parts.setdefault(part.label, [])
        if key not in named:
            named.append(key)
        interrupts[part.label] = part.interrupts
    lines: list[str] = []
    suffix = " (kirocrew restart)" if command else ""
    if gateway:
        lines.append(
            "Restart the gateway for a running instance to pick up: " + ", ".join(gateway) + suffix
        )
    if relay:
        lines.append(
            "Slack runs over the relay, so restart the gateway for a running instance to "
            "pick up: " + ", ".join(relay) + suffix
        )
    for label, named in parts.items():
        lines.append(f"A running gateway restarts {label} alone to pick up: {', '.join(named)}")
        lines.append(f"  Interrupts: {interrupts[label]}")
    return lines
