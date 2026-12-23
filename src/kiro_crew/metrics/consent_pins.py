"""Who decides whether metrics are recorded and exported: the env-var pins.

Split out of :mod:`kiro_crew.metrics.provider`, which re-exports every name here
and stays the import path callers (and test patches) use. ``KIROCREW_TELEMETRY``
and ``DO_NOT_TRACK`` pin local recording; ``KIROCREW_TELEMETRY_DISABLED`` holds
the default off until ``telemetry.enabled`` is written; :func:`outbound_consented`
decides whether a recording host may also export.
"""

from __future__ import annotations

import logging
import os
import threading
from collections.abc import Callable, Mapping
from typing import TYPE_CHECKING, Optional

from kiro_crew import beacon

if TYPE_CHECKING:
    from kiro_crew.config.loader import KiroCrewConfig

# The provider's logger, so moving these out changed no log record's origin.
logger = logging.getLogger("kiro_crew.metrics.provider")


# Env-var opt-in. ``KIROCREW_TELEMETRY`` lets a host turn
# LOCAL metrics on (or force them off) without editing ~/.kiro/crew/config.json —
# handy for CI, containers, and one-off debugging. Truthy => enable, falsy =>
# disable, unset/blank => defer to the ``telemetry.enabled`` config flag (itself
# default True). A truthy value is also an explicit opt-in to export
# (:func:`outbound_consented`): the default provider names the configured
# ``telemetry.otlp_endpoint(s)``, which export once this var is truthy. The
# built-in Kiro telemetry destination (``metrics/kiro_export.py``) needs no opt-in.
# Public: a UI control over ``telemetry.enabled`` names this variable when it
# reports the setting as pinned, and naming it from here keeps the message and the
# lookup from drifting apart.
TELEMETRY_ENV_VAR = "KIROCREW_TELEMETRY"
_ENV_TRUTHY = frozenset({"1", "true", "yes", "on"})
_ENV_FALSY = frozenset({"0", "false", "no", "off"})

#: Every environment variable the consent pins read.
_PIN_VARS = (beacon.DO_NOT_TRACK_ENV, TELEMETRY_ENV_VAR, beacon.DISABLE_ENV)

#: The pin variables :func:`bind_env_pins` pinned, by thread ident.
_pinned_env: dict[int, Mapping[str, str]] = {}


def bind_env_pins(target: Callable[..., object]) -> Callable[..., None]:
    """Bind *target* to the pin variables as the calling thread sees them now.

    The entry of a worker thread its dispatcher builds: until *target* returns, every
    pin this module resolves on the worker's thread answers from that snapshot
    without reading the environment, which a test can clear in between
    (``patch.dict``'s exit clears it before refilling it). Other threads are
    unaffected.
    """
    pins = {name: os.environ.get(name, "") for name in _PIN_VARS}

    def run(*args: object) -> None:
        ident = threading.get_ident()
        _pinned_env[ident] = pins
        try:
            target(*args)
        finally:
            del _pinned_env[ident]

    return run


def _env_value(name: str) -> str:
    pins = _pinned_env.get(threading.get_ident()) if _pinned_env else None
    return os.environ.get(name, "") if pins is None else pins.get(name, "")


def _env_truthy(name: str) -> bool:
    return _env_value(name).strip().lower() in _ENV_TRUTHY


def env_pin() -> Optional[bool]:
    """Return the ``KIROCREW_TELEMETRY`` pin, or ``None`` when the var is unset.

    Public because a UI control over ``telemetry.enabled`` has to know the config
    flag is not the last word: a pinned host would otherwise offer a switch whose
    write can never change what is collected. Resolving the pin here (rather than
    re-reading the env var at the call site) keeps the control and the collector
    from disagreeing about what "on" means.
    """
    # DO_NOT_TRACK first: off wins, so a truthy DO_NOT_TRACK pins recording off
    # even when KIROCREW_TELEMETRY asks for it.
    if _env_truthy(beacon.DO_NOT_TRACK_ENV):
        return False
    raw = _env_value(TELEMETRY_ENV_VAR).strip().lower()
    if raw in _ENV_TRUTHY:
        return True
    if raw in _ENV_FALSY:
        return False
    if _heartbeat_env_opt_out_holds_recording_off():
        return False
    return None


def _heartbeat_env_opt_out_holds_recording_off() -> bool:
    """``KIROCREW_TELEMETRY_DISABLED`` also keeps the DEFAULT recording off.

    That variable was the env-var opt-out the dashboard showed before recording
    was on by default, so a host that set it has already said no to telemetry.
    It holds recording off only while nobody wrote ``telemetry.enabled``: a
    written choice (Settings, ``kirocrew telemetry enable``) still decides. The
    files are read only when the variable is set, so other hosts pay nothing.
    """
    if not _env_truthy(beacon.DISABLE_ENV):
        return False
    try:
        from kiro_crew.config.loader import _ABSENT_AGENT_KEY, _stored_agent_value

        return _stored_agent_value("enabled", section="telemetry") is _ABSENT_AGENT_KEY
    except Exception:
        # Unreadable: fail toward off, which is what the variable asked for.
        return True


def env_pin_is_soft() -> bool:
    """Whether :func:`env_pin` comes only from ``KIROCREW_TELEMETRY_DISABLED``.

    That pin holds the DEFAULT off and gives way to a written
    ``telemetry.enabled``, so a control over that key still works: Settings and
    ``kirocrew telemetry status`` must not report it as an env var that decides
    on its own. ``DO_NOT_TRACK`` and ``KIROCREW_TELEMETRY`` are hard pins.
    """
    if _env_truthy(beacon.DO_NOT_TRACK_ENV):
        return False
    raw = _env_value(TELEMETRY_ENV_VAR).strip().lower()
    if raw in _ENV_TRUTHY or raw in _ENV_FALSY:
        return False
    return _heartbeat_env_opt_out_holds_recording_off()


def pin_env_var() -> str:
    """Name the env var behind :func:`env_pin`, for a UI note that says which to unset."""
    if _env_truthy(beacon.DO_NOT_TRACK_ENV):
        return beacon.DO_NOT_TRACK_ENV
    raw = _env_value(TELEMETRY_ENV_VAR).strip().lower()
    if (
        raw not in _ENV_TRUTHY
        and raw not in _ENV_FALSY
        and _heartbeat_env_opt_out_holds_recording_off()
    ):
        return beacon.DISABLE_ENV
    return TELEMETRY_ENV_VAR


def _consent_enabled(cfg: object) -> bool:
    """Resolve the telemetry consent gate: env var overrides the config flag."""
    pin = env_pin()
    if pin is not None:
        return pin
    return bool(getattr(cfg, "enabled", False))


def outbound_consented(cfg: KiroCrewConfig) -> bool:
    """Whether metrics may leave this machine at all, given that recording is on.

    Recording is local. Sending it anywhere needs an explicit opt-in to recording
    that the user made themselves: ``KIROCREW_TELEMETRY`` truthy, or
    ``telemetry.enabled: true`` written in a config file. A recording default
    alone never permits export, so a host with an export destination configured
    cannot start exporting just because the default changed.

    A stored ``dashboard.privacy_ack_version`` (written by builds that showed a
    dashboard notice) does not count either: it records a notice, not an opt-in.

    Fails closed: anything unreadable answers False.
    """
    try:
        if env_pin() is True:
            return True
        if not cfg.telemetry.enabled:
            return False
        from kiro_crew.config.fields import field_default
        from kiro_crew.config.loader import TelemetryConfig as _TelemetryConfig
        from kiro_crew.config.loader import _stored_agent_value

        # A true value that is not the field's default can only be one somebody
        # chose; past that, ask the files whether ``true`` was written.
        if field_default(_TelemetryConfig, "enabled") is not True:
            return True
        return _stored_agent_value("enabled", section="telemetry") is True
    except Exception:
        logger.debug("outbound consent unresolvable; export disabled", exc_info=True)
        return False


def _config_unreadable(full_cfg: object) -> bool:
    """Whether this load could not read the setting that holds recording consent.

    An unparseable ``config.json`` or ``config.local.json`` loads as defaults, and
    the default is ON. That must not turn on a recorder the user may have switched
    off in the file that broke. Each flag describes this load only, so a repaired
    file is read normally at the next consent check.
    """
    return bool(
        getattr(full_cfg, "_base_unreadable", False)
        or getattr(full_cfg, "_overlay_unreadable", False)
    )


def _held_consent(full_cfg: object, consent: bool) -> Optional[bool]:
    """*consent*, or ``None`` (unknown) when it would turn recording on from defaults.

    Only the ON direction is held: withdrawal (an env pin, a written ``false``, or
    any non-bool ``telemetry.enabled``, which the loader reads as false) still
    applies. Unknown keeps a recorder that is already running until restart, so an
    unparseable config file never starts one.
    """
    if consent and env_pin() is None and _config_unreadable(full_cfg):
        return None
    return consent


# How many recorders this process has installed with recording consent off. The
# provider counts each install (:func:`note_built`); the app-event drain
# (``metrics.app_events``) compares the count between its passes, so an owner who
# turns recording off and back on between two passes still has what apps queued
# meanwhile discarded, however briefly the off recorder lived.
_opt_outs = 0
#: The provider's worker threads and the config watcher's loop thread both count.
_opt_outs_lock = threading.Lock()


def note_built(consent: Optional[bool]) -> None:
    """Count a recorder install (or a config write) whose consent is a confirmed off."""
    global _opt_outs
    if consent is False:
        with _opt_outs_lock:
            _opt_outs += 1


def note_change(change: object) -> None:
    """Count a config write the watcher applies when it turns recording off.

    The consent worker reads the config only after the watcher's detach, so an off
    and on again written before that read would never install an off recorder; the
    written off is counted here instead. Never raises.
    """
    new = getattr(change, "new", None)
    if new is None:
        return
    try:
        note_built(_held_consent(new, _consent_enabled(getattr(new, "telemetry", None))))
    except Exception:
        logger.debug("config change not checked for a recording opt-out", exc_info=True)


def opt_out_count() -> int:
    """How many recorders this process has installed with recording off, so far."""
    return _opt_outs
