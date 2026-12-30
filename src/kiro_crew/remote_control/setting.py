"""Reading and writing the personal Remote Control setting, ``tunnel.relay_enabled``.

There is one control. Turning Remote Control off writes an explicit ``false``, so it
stays off across a restart, whatever the Crew's credential, and across a later
change to the default
(:data:`~kiro_crew.remote_control.defaults.REMOTE_CONTROL_ON_BY_DEFAULT`). An
overlay (``config.local.json``) outranks ``config.json``, so when the overlay names
the key it is written too; an overlay that does not name it is left alone.

Both writes are blocking file IO; a handler calls them off the event loop. A
running gateway notices the change on its own (:mod:`kiro_crew.remote_control.guard`).
"""

from __future__ import annotations

SETTING_PATH = "tunnel.relay_enabled"


def requested() -> bool:
    """Whether config asks for Remote Control, overlay and default included."""
    from kiro_crew.config.loader import KiroCrewConfig
    from kiro_crew.remote_control.hosting import relay_requested

    return relay_requested(KiroCrewConfig.load().tunnel)


def by_default() -> bool:
    """Whether Remote Control is on only because of the default (nobody chose)."""
    from kiro_crew.config.loader import KiroCrewConfig
    from kiro_crew.remote_control.hosting import hosting_by_default

    return hosting_by_default(KiroCrewConfig.load().tunnel)


def personal_by_default() -> bool:
    """Whether a personal Crew, on its own Kiro sign-in, is on only because of the default."""
    from kiro_crew.config.loader import KiroCrewConfig
    from kiro_crew.remote_control import hosting

    return hosting.personal_by_default(KiroCrewConfig.load().tunnel)


def start_problem() -> str | None:
    """Why config keeps the relay from starting, or ``None``. Loads the relay client."""
    from kiro_crew.config.loader import KiroCrewConfig
    from kiro_crew.relay_client.lease import lease_service_url_problem
    from kiro_crew.relay_client.provider import RelaySettings

    settings = RelaySettings.from_config(KiroCrewConfig.load())
    # The URL first, as the start does: with one set, the Region is not used.
    url_problem = lease_service_url_problem(settings.lease_url) if settings.lease_url else None
    if url_problem:
        return f"tunnel.relay_lease_url: {url_problem}"
    problem = settings.lease_region_problem()
    if not problem or problem.startswith("tunnel."):  # a config key keeps its own spelling
        return problem or None
    return f"{problem[:1].upper()}{problem[1:]}"


def locked() -> bool:
    """Whether this build ignores the setting (an LTS build's tunnel lock).

    There the relay never starts whatever config says (``edition_locks.relay_selected``),
    so a restart does not connect and turning it on is refused.
    """
    from kiro_crew.edition_locks import config_path_locked

    return config_path_locked(SETTING_PATH)


def edition_tunnel() -> bool:
    """Whether an edition composed its own tunnel, so the Kiro relay never runs here.

    The answer is no for the relay's own providers (``kiro_relay``) and for the public
    choice while the relay is off at boot (``kiro_relay_off_at_boot``, set by
    ``bootstrap._public_tunnel_provider``): after ``remote-control on`` a restart
    builds the relay there, so an edition that keeps that choice is unchanged. Any
    other tunnel is the edition's own: the setting cannot host, and a restart does
    not connect. The standalone composition always answers no.
    """
    from kiro_crew.platform.context import PROFILE_STANDALONE, current_context

    context = current_context()
    if context.profile == PROFILE_STANDALONE:
        return False
    tunnel = context.tunnel
    core_choice = getattr(tunnel, "kiro_relay", False) or getattr(
        tunnel, "kiro_relay_off_at_boot", False
    )
    return not core_choice


def _set_in(doc: dict, value: bool) -> dict:
    section = doc.get("tunnel")
    if not isinstance(section, dict):
        section = {}
        doc["tunnel"] = section
    section["relay_enabled"] = value
    return doc


def _write(value: bool) -> None:
    from kiro_crew.config.loader import config_local_path, config_path, update_config_locked
    from kiro_crew.config.superseded_defaults import ack_explicit_write

    def _base(doc: dict) -> dict:
        ack_explicit_write(SETTING_PATH, value)
        return _set_in(doc, value)

    update_config_locked(config_path(), mutate=_base)

    overlay = config_local_path()
    if not overlay.exists():
        return

    def _overlay(doc: dict) -> dict | None:
        section = doc.get("tunnel")
        if not isinstance(section, dict) or "relay_enabled" not in section:
            return None
        return _set_in(doc, value)

    update_config_locked(overlay, mutate=_overlay, stamp_meta=False)


def turn_off() -> None:
    """Write ``tunnel.relay_enabled = false`` wherever it decides the value."""
    _write(False)


def turn_on() -> None:
    """Write ``tunnel.relay_enabled = true``; it takes effect at the next restart."""
    _write(True)
