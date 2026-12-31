"""The route a KAS session takes: always Kiro Crew's own engine.

Choosing KAS means Kiro Crew's own pinned engine (:mod:`kiro_crew.acp.kas_bundle`)
and Kiro Crew's own sign-in. No KAS spawn runs through kiro-cli's relay: the
gateway installs the pinned engine when it is missing
(:mod:`kiro_crew.acp.kas_engine_install`), and a host the engine cannot run on is
refused with that reason. The decision is recorded in ``docs/decisions/`` as
"Kiro Crew runs only its own KAS engine and drops kiro-cli".

``agent.kas_bundle`` decides nothing: a saved value is read and
ignored, and the loader logs that once (``config.loader_builders``).

The route of the last spawn is published here for the dashboard and the sign-in
messages. Its shape (:class:`KasRoute`) stays the one the dashboard and the
sign-in sentences already read: ``route`` is ``"bundle"`` on every spawn.

The kiro-cli store readers kept here (:func:`kiro_cli_signed_out`,
:func:`kiro_cli_api_key_set`) answer surfaces that describe kiro-cli itself, such
as the Kiro CLI harness's sign-in sources; no KAS route reads them.
"""

from __future__ import annotations

import logging
import os
import sys
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

from kiro_crew import lts_sign_in as sign_in

logger = logging.getLogger(__name__)

__all__ = [
    "OWN_ENGINE",
    "KasRoute",
    "bundle_route_lacks_sign_in",
    "crew_sign_in_lapsed",
    "crew_sign_in_starts_spawn",
    "kiro_cli_signed_out",
    "last_spawn_route",
    "note_spawn_route",
    "resolve_kas_route",
]


@dataclass(frozen=True)
class KasRoute:
    """One spawn's route: Kiro Crew's own engine.

    ``bundle`` is True on every route this build makes; callers that still
    branch on it read that one answer. ``reason`` is ``""``.
    """

    bundle: bool = True
    reason: str = ""
    #: ``agent.kas_api_key_sign_in`` is on and ``KIRO_API_KEY`` is set, but the
    #: engine was started on the sign-in stored in Kiro Crew, which wins over the
    #: key (``auth.bridge.api_key_waits_on_sign_out``). A sign-in message for that
    #: engine then names the sign-out that lets the key in.
    key_waits: bool = False
    #: ``KIRO_API_KEY`` is set, but Kiro Crew could not read its settings, so the key
    #: is not used (``auth.bridge.api_key_off_for_unread_config``). A sign-in message
    #: for that engine then names the settings file.
    config_unread: bool = False

    @property
    def automatic(self) -> bool:
        """Always False: no setting or host state picks the engine any more."""
        return False

    @property
    def name(self) -> str:
        """``"bundle"``, the spelling the dashboard and CLI print."""
        return "bundle"

    def describe(self) -> str:
        """One line for a person: which engine runs."""
        return "KAS runs on Kiro Crew's own engine"

    def as_dict(self) -> dict[str, object]:
        return {
            "route": self.name,
            "automatic": self.automatic,
            "reason": self.reason,
            "summary": self.describe(),
        }


#: The route every KAS spawn takes.
OWN_ENGINE = KasRoute()


def kiro_cli_api_key_set(environ: Mapping[str, str]) -> bool:
    """Whether a ``KIRO_API_KEY`` reaches kiro-cli: inherited, or in the data home's ``.env``.

    The key is a whole kiro-cli login on its own, with nothing in kiro-cli's
    identity store. Blocking file IO; an unreadable ``.env`` reads as no key.
    """
    from kiro_crew.config.loader import CRED_KIRO_API_KEY, read_env_file_credential

    if (environ.get(CRED_KIRO_API_KEY) or "").strip():
        return True
    return bool(read_env_file_credential(CRED_KIRO_API_KEY))


def kiro_cli_signed_out(*, environ: Mapping[str, str], home: Path) -> bool:
    """Whether kiro-cli's own sign-in is PROVEN absent on this host.

    For the surfaces that describe kiro-cli itself; no KAS spawn asks it. True
    only when no ``KIRO_API_KEY`` is set (inherited or in the data home's
    ``.env``: the key is a whole kiro-cli login on its own) and kiro-cli's own
    identity store was read and holds no login. Every unknown answers False.
    Blocking file IO, SEL-audited by the store reader; inside
    ``lts_sign_in.one_kiro_cli_store_read`` one read answers every call, and the
    readiness service's read of an unchanged store answers it too
    (``kiro_prerequisite.store_identity_fingerprint``).
    """
    try:
        if kiro_cli_api_key_set(environ):
            return False
        from kiro_crew.kiro_prerequisite import (
            identity_store_is_relocated,
            kiro_identity_store_path,
            store_identity_fingerprint,
        )

        # A store moved off the fixed anchor is not read here, so an empty
        # anchor proves nothing about the real one.
        if identity_store_is_relocated(sys.platform, home, dict(environ)):
            return False
        path = kiro_identity_store_path(sys.platform, home, dict(environ))

        def _read() -> tuple[str, bool]:
            definitive: list[bool] = []
            fingerprint = store_identity_fingerprint(path, definitive=definitive)
            return fingerprint, definitive == [True]

        fingerprint, definitive = sign_in.kiro_cli_identity_read(path, _read)
    except Exception:  # noqa: BLE001 - an unreadable answer proves nothing
        logger.debug("could not read kiro-cli's sign-in", exc_info=True)
        return False
    return fingerprint == "" and definitive


def _crew_holds_usable_sign_in() -> bool:
    """Whether Kiro Crew's own sign-in can serve a spawn. Raises on an unreadable vault.

    A workload-identity host (:mod:`kiro_crew.workload_identity`) answers True
    without reading the vault: its JWT-SVID is the Crew's sign-in. So does a pod
    given its host's socket (:mod:`kiro_crew.pod_host_sign_in`): its engine
    borrows the host's Crew sign-in.
    """
    from kiro_crew import pod_host_sign_in, workload_identity

    if pod_host_sign_in.active() or workload_identity.active():
        return True
    return sign_in.resolve(policy=sign_in.OSS).source is sign_in.Source.VAULT


def resolve_kas_route(
    *,
    environ: Mapping[str, str] | None = None,
    home: Path | None = None,
    pin: str = "",
) -> KasRoute:
    """The route the next KAS spawn takes: :data:`OWN_ENGINE`. No IO; never raises.

    The arguments are the ones the callers that describe a spawn pass (``kirocrew
    doctor``, ``kirocrew kas route``, the install probe, the chat sharing gate);
    no setting, environment, kiro-cli install or Bot pin moves the route.
    """
    del environ, home, pin
    return OWN_ENGINE


def crew_sign_in_starts_spawn(
    *,
    environ: Mapping[str, str] | None = None,
    home: Path | None = None,
) -> bool:
    """Whether the next KAS spawn starts on Kiro Crew's own usable sign-in.

    The engine takes no other sign-in (``agent.kas_api_key_sign_in`` aside, which
    :func:`bundle_route_lacks_sign_in` names). The vault entry must resolve
    (``lts_sign_in.resolve``): a lapsed one answers False. Blocking (vault read);
    never raises.
    """
    del environ, home
    try:
        return _crew_holds_usable_sign_in()
    except Exception:  # noqa: BLE001 - an unreadable vault is no usable sign-in
        return False


def bundle_route_lacks_sign_in(
    *,
    environ: Mapping[str, str] | None = None,
    home: Path | None = None,
    pin: str = "",
) -> bool:
    """Whether the next KAS spawn has no usable Crew sign-in to start on.

    That chat cannot start: the engine runs no kiro-cli, so Kiro Crew's own
    sign-in is the only one it takes. False in KAS machine mode, where the host's
    token file is the engine's sign-in, where ``agent.kas_api_key_sign_in`` has the
    engine sign in with ``KIRO_API_KEY``, and whenever the answer cannot be worked
    out (an unreadable store), so a guess never asks anyone to sign in. *home* and
    *pin* are accepted for the callers that pass them; neither changes the answer.
    Blocking (vault and config reads); never raises.
    """
    del home, pin
    try:
        from kiro_crew.agent_sdk.kas_machine import configured_machine_auth

        if configured_machine_auth() is not None:
            return False
        try:
            if _crew_holds_usable_sign_in():
                return False
        except sign_in.SignInError:
            pass  # no usable sign-in
        # agent.kas_api_key_sign_in: the engine signs in with KIRO_API_KEY, so the
        # chat starts. warn=False: the dashboard asks this on a timer.
        from kiro_crew.auth.bridge import api_key_sign_in_applies

        return not api_key_sign_in_applies(os.environ if environ is None else environ, warn=False)
    except Exception:  # noqa: BLE001 - unknown answers False, never a prompt
        return False


def crew_sign_in_lapsed(*, pin: str = "") -> bool:
    """Whether the stored Kiro Crew sign-in a KAS spawn takes does not resolve.

    A stored entry makes every KAS spawn take it (``auth.bridge.vault_holds_identity``),
    so one that lapsed (expired with nothing to renew it, or a renewal Kiro refused
    once it expired) stops it, and so does one that cannot be read: the spawn takes
    it and fails on it. False in KAS machine mode and on a workload-identity host,
    whose spawns never take it, when ``agent.kas_api_key_first`` has the engine sign
    in with the key instead, and on any other failure. *pin* is accepted for the
    callers that pass a Bot's pin; every route is Crew's own engine. Blocking
    (config and vault reads); never raises.
    """
    try:
        from kiro_crew.agent_sdk.kas_machine import configured_machine_auth
        from kiro_crew.auth.bridge import api_key_sign_in_applies, vault_holds_identity

        if configured_machine_auth() is not None:
            return False
        if api_key_sign_in_applies(os.environ, warn=False):
            return False
        if not vault_holds_identity(warn=False):
            return False
        try:
            return not _crew_holds_usable_sign_in()
        except sign_in.SignInError:
            return True
    except Exception:  # noqa: BLE001 - unknown answers False, never a prompt
        return False


#: The route the last KAS spawn in this process took, ``None`` before the first.
#: One slot: the dashboard and the sign-in messages describe the engine that is
#: running, and only the latest spawn says which one that is.
_LAST_SPAWN_ROUTE: KasRoute | None = None


def note_spawn_route(route: KasRoute) -> None:
    """Record and log the route a KAS spawn took, once per change of route."""
    global _LAST_SPAWN_ROUTE
    if route == _LAST_SPAWN_ROUTE:
        return
    _LAST_SPAWN_ROUTE = route
    logger.info("KAS route: %s (%s)", route.name, route.describe())


def last_spawn_route() -> KasRoute | None:
    """The route of the last KAS spawn in this process, or ``None``. No IO."""
    return _LAST_SPAWN_ROUTE
