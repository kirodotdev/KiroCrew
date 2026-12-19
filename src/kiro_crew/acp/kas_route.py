"""Which spawn route a KAS session takes: kiro-cli's relay or Kiro Crew's own engine.

Choosing KAS means Kiro Crew's own engine and Kiro Crew's own sign-in. The relay
(``kiro-cli acp --agent-engine v3``) is still used where it can run, because a
host that already has a working kiro-cli keeps the engine it was given. Where it
cannot run, the bundle route (:mod:`kiro_crew.acp.kas_bundle`) is used instead,
and the gateway installs the pinned engine if it is missing
(:mod:`kiro_crew.acp.kas_engine_install`). The decision is recorded in
``docs/decisions/`` as "Choosing KAS runs Kiro Crew's own engine and sign-in".

The rule, in order:

1. ``agent.kas_bundle`` on: the bundle route, as configured.
1a. The ``chat_runtime_sharing`` feature preview on (with the runtime fabric off;
   on, sharing on by default moves no route), the route open to the switch
   (rule 2) and no ``KIROCREW_KIRO_BIN`` (rule 4): the bundle route
   (:func:`sharing_preview_selects_bundle`). A spawn whose engine cannot be
   installed or started continues with the rules below.
1b. ``agent.kas_bundle`` unset in a build that prefers the engine
   (:mod:`kiro_crew.acp.kas_build_default`), the route open to the switch (rules 2
   and 4) and a usable Kiro Crew sign-in: the bundle route
   (:func:`build_default_selects_bundle`). kiro-cli's sign-in is never copied, so
   a host signed in only to kiro-cli keeps the relay until Kiro Crew is signed in.
   While a failed first switch cools down, a host the engine never ran on keeps
   the relay too.
2. The harness choice stored as the Kiro CLI pick (``"kiro"``): the relay. The
   choice is the session's own Bot pin (``agents.<name>.acp_backend``) when it
   has one, else ``agent.acp_backend``. That pick runs on KAS only because
   kiro-cli itself offers v3 (the decision entry "A Kiro CLI harness choice runs
   on Kiro Crew's KAS path"), so it never moves onto an engine kiro-cli does not
   serve.
3. No kiro-cli resolves: the bundle route.
4. kiro-cli resolves, and is not the operator's own ``KIROCREW_KIRO_BIN`` (that
   binary is never second-guessed), but cannot run a session: kiro-cli's own sign-in is proven
   absent (its store read and empty, no ``KIRO_API_KEY``), and the relay cannot
   use Kiro Crew's sign-in in its place (no vault identity, or an entry that
   passes the launcher's own sign-in check: a ``kiro-cli`` below 3.0.0 with no
   ``kiro-cli-chat`` beside it). The bundle route.
5. Otherwise the relay.

The switch is never silent: the harness logs it at each change of route, and the
route of the last spawn is published here for the dashboard and the sign-in
messages. ``kirocrew doctor`` and ``kirocrew kas route`` compute it fresh.

Only proof moves a spawn: a store that cannot be read, or one holding a login this
reader cannot identify, keeps the relay, whose own error then names the cause.
"""

from __future__ import annotations

import logging
import os
import sys
import time
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

from kiro_crew import lts_sign_in as sign_in
from kiro_crew.acp_backends import STORED_BACKEND_KIRO

logger = logging.getLogger(__name__)

__all__ = [
    "REASON_BUILD_DEFAULT",
    "REASON_CONFIGURED",
    "REASON_KIRO_CLI_LAUNCHER",
    "REASON_KIRO_CLI_SIGNED_OUT",
    "REASON_NO_KIRO_CLI",
    "REASON_SHARING_PREVIEW",
    "KasRoute",
    "build_default_reason",
    "build_default_selects_bundle",
    "bundle_route_lacks_sign_in",
    "crew_sign_in_lapsed",
    "crew_sign_in_moves_to_bundle",
    "crew_sign_in_starts_spawn",
    "kiro_cli_signed_out",
    "last_spawn_route",
    "note_preview_bundle_failed",
    "note_spawn_route",
    "relay_unusable_reason",
    "resolve_kas_route",
    "sharing_preview_selects_bundle",
]

#: ``agent.kas_bundle`` is on.
REASON_CONFIGURED = "configured"
#: No kiro-cli resolves on this host.
REASON_NO_KIRO_CLI = "no_kiro_cli"
#: kiro-cli resolves but is not signed in, and Kiro Crew's sign-in cannot reach
#: the engine through it.
REASON_KIRO_CLI_SIGNED_OUT = "kiro_cli_signed_out"
#: The relay, entered through the kiro-cli launcher on a route that never moves
#: (the operator's ``KIROCREW_KIRO_BIN``, or a stored Kiro CLI pick): only
#: kiro-cli's own sign-in starts it, so its remedy is ``kiro-cli login``.
REASON_KIRO_CLI_LAUNCHER = "kiro_cli_launcher"
#: The ``chat_runtime_sharing`` feature preview is on (with the runtime fabric off;
#: on, ``chat_runtime_sharing_preview_on`` answers False): a shared chat must run on
#: an engine that answers several chats at once, and Crew's pinned engine is the
#: one Crew can vouch for, so the preview moves KAS onto it without
#: ``agent.kas_bundle``. A spawn falls back to the default route when the engine
#: cannot be installed or started (``KasHarness.resolve_spawn``).
REASON_SHARING_PREVIEW = "chat_runtime_sharing"
#: ``agent.kas_bundle`` is unset, this build prefers Crew's engine and Kiro
#: Crew is signed in (rule 1b, :mod:`kiro_crew.acp.kas_build_default`).
REASON_BUILD_DEFAULT = "build_default"

_REASON_TEXT = {
    REASON_CONFIGURED: "agent.kas_bundle is on",
    REASON_SHARING_PREVIEW: "the ACP runtime sharing preview is on",
    REASON_BUILD_DEFAULT: "it is this build's default",
    REASON_NO_KIRO_CLI: "kiro-cli is not installed",
    REASON_KIRO_CLI_SIGNED_OUT: "kiro-cli is not signed in",
    REASON_KIRO_CLI_LAUNCHER: "it needs kiro-cli's own sign-in",
}


@dataclass(frozen=True)
class KasRoute:
    """One route decision. ``reason`` is ``""`` on the relay."""

    bundle: bool
    reason: str = ""
    #: On the launcher relay: whether Crew's vault answers the engine's credential
    #: callback too, so either sign-in can be the one that failed. On a relay
    #: :func:`resolve_kas_route` predicts with the automatic switch open: whether
    #: the spawn enters through ``kiro-cli-chat`` on Crew's vault, so Crew's
    #: sign-in alone starts it. A spawn records it only on the launcher relay.
    crew_auth: bool = False
    #: On the bundle route: ``agent.kas_api_key_sign_in`` is on and ``KIRO_API_KEY``
    #: is set, but the engine was started on the sign-in stored in Kiro Crew, which
    #: wins over the key (``auth.bridge.api_key_waits_on_sign_out``). A sign-in
    #: message for that engine then names the sign-out that lets the key in.
    key_waits: bool = False

    @property
    def automatic(self) -> bool:
        """Whether the bundle route was chosen without ``agent.kas_bundle``.

        The relay cannot run here, or the ``chat_runtime_sharing`` preview picked
        Crew's engine (never with the fabric on): either way the setting is off and the gateway installs the
        engine at the first chat.
        """
        return self.bundle and self.reason in (
            REASON_NO_KIRO_CLI,
            REASON_KIRO_CLI_SIGNED_OUT,
            REASON_SHARING_PREVIEW,
            REASON_BUILD_DEFAULT,
        )

    @property
    def name(self) -> str:
        """``"bundle"`` or ``"relay"``, the spelling the dashboard and CLI print."""
        return "bundle" if self.bundle else "relay"

    def describe(self) -> str:
        """One line for a person: which engine runs and, when switched, why."""
        if not self.bundle:
            if self.reason == REASON_KIRO_CLI_LAUNCHER:
                return "KAS runs through kiro-cli's relay, which needs kiro-cli's own sign-in"
            return "KAS runs through kiro-cli's relay"
        why = _REASON_TEXT.get(self.reason, "")
        if self.automatic:
            return f"KAS runs on Kiro Crew's own engine because {why}"
        return (
            f"KAS runs on Kiro Crew's own engine ({why})"
            if why
            else ("KAS runs on Kiro Crew's own engine")
        )

    def as_dict(self) -> dict[str, object]:
        return {
            "route": self.name,
            "automatic": self.automatic,
            "reason": self.reason,
            "summary": self.describe(),
        }


RELAY = KasRoute(bundle=False)


def kiro_cli_api_key_set(environ: Mapping[str, str]) -> bool:
    """Whether a ``KIRO_API_KEY`` reaches kiro-cli: inherited, or in the data home's ``.env``.

    The key is a whole kiro-cli login on its own, with nothing in kiro-cli's
    identity store. Blocking file IO; raises when the ``.env`` cannot be read.
    """
    from kiro_crew.config.loader import CRED_KIRO_API_KEY, read_env_file_credential

    if (environ.get(CRED_KIRO_API_KEY) or "").strip():
        return True
    return bool(read_env_file_credential(CRED_KIRO_API_KEY))


def kiro_cli_signed_out(*, environ: Mapping[str, str], home: Path) -> bool:
    """Whether kiro-cli's own sign-in is PROVEN absent on this host.

    True only when no ``KIRO_API_KEY`` is set (inherited or in the data home's
    ``.env``: the key is a whole kiro-cli login on its own) and kiro-cli's own
    identity store was read and holds no login. Every unknown answers False, so
    a store that will not open, or a login this reader cannot identify, keeps
    the relay. Blocking file IO, SEL-audited by the store reader; inside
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
        logger.debug("could not read kiro-cli's sign-in for the KAS route", exc_info=True)
        return False
    return fingerprint == "" and definitive


def _crew_holds_usable_sign_in() -> bool:
    """Whether Kiro Crew's own sign-in can serve a bundle spawn. Raises on an unreadable vault.

    A workload-identity host (:mod:`kiro_crew.workload_identity`) answers True
    without reading the vault: its JWT-SVID is the Crew's sign-in. So does a pod
    given its host's socket (:mod:`kiro_crew.pod_host_sign_in`): its bundle engine
    borrows the host's Crew sign-in. A relay never does, so a relay decision asks
    :func:`_crew_vault_holds_usable_sign_in` instead.
    """
    from kiro_crew import pod_host_sign_in

    if pod_host_sign_in.active():
        return True
    return _crew_vault_holds_usable_sign_in()


def _crew_vault_holds_usable_sign_in() -> bool:
    """:func:`_crew_holds_usable_sign_in` without a pod host's: the vault or a workload."""
    from kiro_crew import workload_identity

    if workload_identity.active():
        return True
    return sign_in.resolve(policy=sign_in.OSS).source is sign_in.Source.VAULT


def relay_unusable_reason(
    *,
    kiro_bin: str | None,
    environ: Mapping[str, str],
    home: Path,
    vault_identity: bool,
    crew_entry_skips_launcher: bool,
) -> str:
    """Why the relay cannot run a session here (rules 3 and 4), or ``""``.

    *crew_entry_skips_launcher* is whether a Crew-owned relay spawn skips the
    launcher's own sign-in check (:func:`crew_entry_skips_launcher`).
    """
    if not kiro_bin:
        return REASON_NO_KIRO_CLI
    if is_operator_override(kiro_bin, environ):
        # The operator named this binary with ``KIROCREW_KIRO_BIN``; it may sign
        # in some other way (a wrapper, a test backend), so it is never second-guessed.
        return ""
    if vault_identity and crew_entry_skips_launcher:
        return ""
    if kiro_cli_signed_out(environ=environ, home=home):
        return REASON_KIRO_CLI_SIGNED_OUT
    return ""


def _stored_as_kiro_pick() -> bool:
    try:
        from kiro_crew.config.loader_document import acp_backend_stored_as_kiro

        return acp_backend_stored_as_kiro()
    except Exception:  # noqa: BLE001 - an unreadable document is no Kiro CLI pick
        return False


def automatic_switch_allowed(pin: str = "") -> bool:
    """Rule 2: a stored Kiro CLI pick never leaves kiro-cli. Blocking (reads config).

    *pin* is the session's own Bot pin as stored; ``""`` means it has none, and
    the installation's ``agent.acp_backend`` decides.
    """
    if pin:
        return pin != STORED_BACKEND_KIRO
    return not _stored_as_kiro_pick()


def sharing_preview_selects_bundle(
    *, pin: str = "", environ: Mapping[str, str] | None = None
) -> bool:
    """Whether the ``chat_runtime_sharing`` preview moves this KAS spawn onto the bundle.

    True only with the preview on (never with the runtime fabric on), a route still open to the switch (rule 2: a
    stored Kiro CLI pick stays on kiro-cli), no ``KIROCREW_KIRO_BIN`` (rule 4:
    the operator's binary is never second-guessed), a usable Kiro Crew sign-in
    (the bundle runs no kiro-cli, so it starts on Crew's sign-in alone; a host
    signed in only through kiro-cli keeps the relay), and no preview-selected
    engine start that failed within :data:`PREVIEW_BUNDLE_COOLDOWN_SECS`
    (:func:`note_preview_bundle_failed`). Off, routing is exactly the rules above.
    Blocking (reads config and the vault); never raises, and an unreadable config
    or sign-in answers False.
    """
    environ = os.environ if environ is None else environ
    if (environ.get("KIROCREW_KIRO_BIN") or "").strip() or _preview_bundle_cooling_down():
        return False
    try:
        from kiro_crew.acp.chat_runtime_sharing import (
            chat_runtime_sharing_harness_enabled,
            chat_runtime_sharing_preview_on,
        )
        from kiro_crew.agent_sdk.backends import ACP_BACKEND_KAS
        from kiro_crew.config import live

        # Only the stored preview moves the spawn (with the fabric on, sharing on by
        # default shares on the route the spawn already takes, where its engine
        # allows). KAS's own switch off: no KAS chat can share, so the route stays.
        cfg = live.adopted()
        if not (
            chat_runtime_sharing_preview_on(cfg)
            and chat_runtime_sharing_harness_enabled(cfg, ACP_BACKEND_KAS)
        ):
            return False
    except Exception:  # noqa: BLE001 - an unreadable config keeps the default route
        logger.debug("could not read the chat_runtime_sharing preview", exc_info=True)
        return False
    if not automatic_switch_allowed(pin):
        return False
    try:
        crew_signed_in = _crew_holds_usable_sign_in()
    except Exception:  # noqa: BLE001 - an unreadable vault proves no Crew sign-in
        crew_signed_in = False
    if not crew_signed_in:
        _log_preview_skip("Kiro Crew has no usable sign-in; KAS keeps its default route")
    return crew_signed_in


#: Why the preview last kept KAS off the bundle, so the reason is logged once per
#: change rather than at every spawn.
_PREVIEW_SKIP_LOGGED = ""
#: The error of the last preview-selected bundle start that failed in this
#: process, or ``""``, and when it failed (``time.monotonic``). While
#: :data:`PREVIEW_BUNDLE_COOLDOWN_SECS` have not passed since, the preview does
#: not choose the bundle (and the sharing gate, which reads the same route, does
#: not share); after that the next spawn tries the engine again.
_PREVIEW_BUNDLE_FAILED = ""
_PREVIEW_BUNDLE_FAILED_AT = 0.0
#: How long one failed preview-selected engine start keeps KAS on its default route.
PREVIEW_BUNDLE_COOLDOWN_SECS = 600.0


def _build_default_open(pin: str, environ: Mapping[str, str], *, cooldown: bool = True) -> bool:
    """Every condition of rule 1b except Kiro Crew's sign-in, and the first-switch
    cooldown only with *cooldown*. Blocking; never raises."""
    from kiro_crew.acp import kas_build_default as build_default

    if (environ.get("KIROCREW_KIRO_BIN") or "").strip():
        return False
    try:
        from kiro_crew.config.loader_document import kas_bundle_declared

        if kas_bundle_declared():
            return False
    except Exception:  # noqa: BLE001 - an unreadable config keeps the default route
        logger.debug("could not read agent.kas_bundle", exc_info=True)
        return False
    if not build_default.kas_bundle_preferred_by_build():
        return False
    if (
        cooldown
        and build_default.first_switch_cooling_down()
        and not build_default.engine_has_run()
    ):
        return False
    # A preview-chosen start that just failed respawns through here: it keeps the
    # relay for the preview's cooldown too, so the fallback is not undone.
    if _preview_bundle_cooling_down():
        return False
    return automatic_switch_allowed(pin)


def _crew_signed_in() -> bool:
    try:
        return _crew_holds_usable_sign_in()
    except Exception:  # noqa: BLE001 - an unreadable vault proves no Crew sign-in
        return False


def build_default_selects_bundle(
    *, pin: str = "", environ: Mapping[str, str] | None = None, cooldown: bool = True
) -> bool:
    """Rule 1b: whether this build's preference moves this KAS spawn to the bundle.

    True only with ``agent.kas_bundle`` unset (a saved value always wins), a build
    that prefers the engine, no ``KIROCREW_KIRO_BIN`` (rule 4), a route open to the
    switch (rule 2: a stored Kiro CLI pick stays on kiro-cli), a usable Kiro Crew
    sign-in, and no failed first switch cooling down on a host the engine never ran
    on. A host the engine already ran on keeps it without the sign-in: it is fixed
    in place, so a lapsed sign-in shows the Kiro sign-in prompt
    (``bundle_route_lacks_sign_in``) instead of moving chats back to kiro-cli.
    Blocking (reads config and the vault); never raises, and anything it cannot
    read answers False, which keeps the rules below.
    """
    from kiro_crew.acp import kas_build_default as build_default

    environ = os.environ if environ is None else environ
    if not _build_default_open(pin, environ, cooldown=cooldown):
        return False
    return _crew_signed_in() or build_default.engine_has_run()


def build_default_reason(*, environ: Mapping[str, str], home: Path) -> str:
    """The reason rule 1b's bundle route names. Blocking; never raises.

    The build default, except on a host the engine already ran on with no usable
    Kiro Crew sign-in: that host keeps the engine fixed in place, and its first
    spawn took the bundle route by rule 3 or 4, so the reason those rules give
    (``kiro-cli is not installed``) is kept. Otherwise a sign-in reply, ``kirocrew
    doctor`` and ``kirocrew kas status`` would name another reason once the engine
    had run once. A failed check names the build default.
    """
    if _crew_signed_in():
        return REASON_BUILD_DEFAULT
    try:
        return _relay_unusable_here(environ, home) or REASON_BUILD_DEFAULT
    except Exception:  # noqa: BLE001 - an unknown keeps the rule's own reason
        logger.debug("could not tell why the KAS relay cannot run", exc_info=True)
        return REASON_BUILD_DEFAULT


def crew_sign_in_moves_to_bundle(
    *, environ: Mapping[str, str] | None = None, home: Path | None = None
) -> bool:
    """Whether signing in to Kiro Crew would move the next KAS spawn onto the engine.

    True when rule 1b holds but for the sign-in, and the spawn now keeps kiro-cli's
    relay: kiro-cli is signed in here and Kiro Crew is not. The dashboard asks the
    person to sign in once; kiro-cli's own login is never copied. Blocking; never
    raises.
    """
    environ = os.environ if environ is None else environ
    try:
        if not _build_default_open("", environ) or _crew_signed_in():
            return False
        return not resolve_kas_route(environ=environ, home=home).bundle
    except Exception:  # noqa: BLE001 - unknown answers False, never a prompt
        return False


def _preview_bundle_cooling_down() -> bool:
    if not _PREVIEW_BUNDLE_FAILED:
        return False
    return time.monotonic() - _PREVIEW_BUNDLE_FAILED_AT < PREVIEW_BUNDLE_COOLDOWN_SECS


def _log_preview_skip(why: str) -> None:
    global _PREVIEW_SKIP_LOGGED
    if why != _PREVIEW_SKIP_LOGGED:
        _PREVIEW_SKIP_LOGGED = why
        logger.warning("chat-runtime-sharing: %s", why)


def note_preview_bundle_failed(detail: str) -> None:
    """Record that a start the preview put on the bundle failed; spawns fall back for a while."""
    global _PREVIEW_BUNDLE_FAILED, _PREVIEW_BUNDLE_FAILED_AT
    _PREVIEW_BUNDLE_FAILED = detail or "start failed"
    _PREVIEW_BUNDLE_FAILED_AT = time.monotonic()
    _log_preview_skip(
        f"Crew's KAS engine failed to start ({_PREVIEW_BUNDLE_FAILED}); KAS keeps its "
        f"default route and chats keep their own process for {PREVIEW_BUNDLE_COOLDOWN_SECS:g}s"
    )


def resolve_kas_route(
    *,
    environ: Mapping[str, str] | None = None,
    home: Path | None = None,
    pin: str = "",
) -> KasRoute:
    """The route the next KAS spawn takes, computed fresh. Blocking; never raises.

    The same rule :meth:`kiro_crew.acp.harness.kas.KasHarness.resolve_spawn`
    applies, for the callers that describe a spawn instead of making one
    (``kirocrew doctor``, ``kirocrew kas route``, the install probe, the chat
    sharing gate). A failed kiro-cli lookup answers the relay, whose own error
    names the failure.
    *pin* is the session's own Bot pin as stored (``crewmate_harness.route_pin``),
    judged by rule 2 as the spawn judges it; ``""`` asks about the installation.
    With the ``chat_runtime_sharing`` preview on, the bundle route is chosen
    before the relay rules (:func:`sharing_preview_selects_bundle`). With the
    automatic switch open, the relay carries ``crew_auth`` when the vault holds
    an identity and the spawn skips the launcher (:func:`crew_entry_skips_launcher`);
    a stored Kiro CLI pick answers the plain relay.

    """
    from kiro_crew.config import live

    environ = os.environ if environ is None else environ
    home = Path.home() if home is None else home
    try:
        if live.adopted().agent.kas_bundle:
            return KasRoute(bundle=True, reason=REASON_CONFIGURED)
    except Exception:  # noqa: BLE001 - unreadable config keeps the default route rules
        logger.debug("could not read agent.kas_bundle", exc_info=True)
    if sharing_preview_selects_bundle(pin=pin, environ=environ):
        return KasRoute(bundle=True, reason=REASON_SHARING_PREVIEW)
    if build_default_selects_bundle(pin=pin, environ=environ):
        return KasRoute(bundle=True, reason=build_default_reason(environ=environ, home=home))
    if not automatic_switch_allowed(pin):
        return RELAY
    try:
        from kiro_crew.acp.client import _resolve_kiro_bin

        kiro_bin = _resolve_kiro_bin(environ=environ, home=home)
    except Exception:  # noqa: BLE001 - a failed check is not an absent install
        return RELAY
    vault_identity = False
    skips_launcher = False
    if kiro_bin:
        try:
            from kiro_crew.auth.bridge import vault_holds_identity

            vault_identity = vault_holds_identity()
        except Exception:  # noqa: BLE001 - the vault probe never decides on a failure
            vault_identity = False
        skips_launcher = crew_entry_skips_launcher(kiro_bin, environ)
    reason = relay_unusable_reason(
        kiro_bin=kiro_bin,
        environ=environ,
        home=home,
        vault_identity=vault_identity,
        crew_entry_skips_launcher=skips_launcher,
    )
    if reason:
        return KasRoute(bundle=True, reason=reason)
    # The harness swaps in the chat binary only for a vault spawn that skips the launcher.
    return KasRoute(bundle=False, crew_auth=True) if vault_identity and skips_launcher else RELAY


def relay_can_run(*, environ: Mapping[str, str] | None = None, home: Path | None = None) -> bool:
    """Whether kiro-cli's relay could run the next KAS spawn here (rules 3 and 4).

    False with no kiro-cli, or one whose own sign-in is proven absent where Kiro
    Crew's cannot stand in. The first-switch fallback asks this: a host with no usable
    relay has nothing to fall back to, so its engine is fixed in place. Blocking;
    never raises, and a failed check answers True (the relay's own error then names
    the cause, as everywhere else).
    """
    environ = os.environ if environ is None else environ
    home = Path.home() if home is None else home
    try:
        return not _relay_unusable_here(environ, home)
    except Exception:  # noqa: BLE001 - an unknown keeps the relay's own error
        logger.debug("could not tell whether the KAS relay can run", exc_info=True)
        return True


def _relay_unusable_here(environ: Mapping[str, str], home: Path) -> str:
    """:func:`relay_unusable_reason` for this host's kiro-cli and vault. Blocking; raises."""
    from kiro_crew.acp.client import _resolve_kiro_bin

    kiro_bin = _resolve_kiro_bin(environ=environ, home=home)
    vault_identity = False
    skips_launcher = False
    if kiro_bin:
        from kiro_crew.auth.bridge import vault_holds_identity

        vault_identity = vault_holds_identity()
        skips_launcher = crew_entry_skips_launcher(kiro_bin, environ)
    return relay_unusable_reason(
        kiro_bin=kiro_bin,
        environ=environ,
        home=home,
        vault_identity=vault_identity,
        crew_entry_skips_launcher=skips_launcher,
    )


def relay_runs_on_kiro_cli_sign_in(*, environ: Mapping[str, str], home: Path) -> bool:
    """Would a KAS session with no Kiro Crew sign-in run on kiro-cli's own sign-in?

    For a surface that tells a person which sign-in their sessions use, before or
    after Kiro Crew's own is removed. True only when the bundle is not configured,
    kiro-cli is found, and the relay could run without a vault identity
    (:func:`relay_unusable_reason`). Every failed check answers False, so nothing is
    promised that a spawn might not do. Blocking; never raises.
    """
    from kiro_crew.config.loader import KiroCrewConfig

    try:
        if KiroCrewConfig.load().agent.kas_bundle:
            return False
        # Rule 1b keeps the engine with no Kiro Crew sign-in on a host it already ran
        # on: such a session never runs on kiro-cli's sign-in.
        from kiro_crew.acp import kas_build_default

        if _build_default_open("", environ) and kas_build_default.engine_has_run():
            return False
        from kiro_crew.acp.client import _resolve_kiro_bin

        kiro_bin = _resolve_kiro_bin(environ=environ, home=home)
        if not kiro_bin:
            return False
        return not relay_unusable_reason(
            kiro_bin=kiro_bin,
            environ=environ,
            home=home,
            vault_identity=False,
            crew_entry_skips_launcher=False,
        )
    except Exception:  # noqa: BLE001 - an unknown route promises nothing
        logger.debug("could not tell whether the relay runs on kiro-cli's sign-in", exc_info=True)
        return False


def is_operator_override(binary: str, environ: Mapping[str, str]) -> bool:
    """Is *binary* the operator's own ``KIROCREW_KIRO_BIN`` choice?

    *binary* is matched against the override in each form the resolver hands it
    through: its ``abspath`` (``snapshot_trusted_acp_executable`` on POSIX), and
    on Windows its ``realpath`` too, because ``find_kiro_cli_candidates`` and the
    Windows snapshot canonicalise every candidate. There an 8.3 short name, such
    as the ``RUNNER~1`` in a GitHub-hosted runner's ``%TEMP%``, comes back spelled
    long. No ``realpath`` on POSIX, where the resolver keeps the spelling: the
    operator named THIS path, and another path that leads to the same file is
    not it. Blocking on Windows (``realpath`` reads the filesystem).
    """
    override = (environ.get("KIROCREW_KIRO_BIN") or "").strip()
    if not override:
        return False
    named = {os.path.abspath(override)}
    if sys.platform == "win32":
        try:
            named.add(os.path.realpath(override))
        except OSError:
            pass
    return os.path.normcase(os.path.abspath(binary)) in {os.path.normcase(p) for p in named}


def crew_entry_skips_launcher(kiro_bin: str, environ: Mapping[str, str]) -> bool:
    """Whether a Crew-owned relay spawn of *kiro_bin* skips a launcher's own sign-in check.

    True when *kiro_bin* already is the chat binary (the desktop's bundled entry,
    Windows's one ``kiro-cli.exe``, or a standalone ``kiro-cli`` 3.0.0 or later,
    :func:`kiro_cli.standalone_kiro_cli`), or when the harness swaps the launcher
    for its ``kiro-cli-chat`` sibling; never for the operator's ``KIROCREW_KIRO_BIN``.
    Blocking: a stat, then for a ``kiro-cli`` with no sibling its version
    (:func:`kiro_cli.resolved_kiro_cli_version`: the pin's own read, or the
    sandboxed read of a file found only through ``PATH``); an unread version
    keeps it a launcher.
    """
    if is_operator_override(kiro_bin, environ):
        return False
    from kiro_crew.kiro_cli import (
        KIRO_CLI_NAME,
        chat_sibling,
        resolved_kiro_cli_version,
        standalone_kiro_cli,
    )
    from kiro_crew.kiro_cli_bundle import BUNDLED_KIRO_CLI_ENTRY

    # Already the chat binary (the desktop's bundled entry), or Windows, whose one
    # ``kiro-cli.exe`` is the chat binary itself: there is no launcher to skip.
    if sys.platform == "win32" or os.path.basename(kiro_bin) == BUNDLED_KIRO_CLI_ENTRY:
        return True
    if chat_sibling(kiro_bin) is not None:
        return True
    return os.path.basename(kiro_bin) == KIRO_CLI_NAME and standalone_kiro_cli(
        resolved_kiro_cli_version(kiro_bin)
    )


def crew_sign_in_starts_spawn(
    *,
    environ: Mapping[str, str] | None = None,
    home: Path | None = None,
) -> bool:
    """Whether the next KAS spawn starts on Kiro Crew's own usable sign-in alone.

    The bundle route runs no kiro-cli, and the relay entered through
    ``kiro-cli-chat`` skips the launcher's own sign-in check; any other relay
    spawn passes that check, so it needs kiro-cli's sign-in too. The vault
    entry must resolve (``lts_sign_in.resolve``): a lapsed one answers False,
    where ``auth.bridge.vault_holds_identity`` still names the spawn
    Crew-owned. Blocking (vault, kiro-cli store and config reads); never raises.
    """
    environ = os.environ if environ is None else environ
    home = Path.home() if home is None else home
    try:
        if not _crew_holds_usable_sign_in():
            return False
        # Local, as in resolve_kas_route: this module loads while acp.client imports.
        from kiro_crew.acp.client import _resolve_kiro_bin

        kiro_bin = _resolve_kiro_bin(environ=environ, home=home)
        if kiro_bin and crew_entry_skips_launcher(kiro_bin, environ):
            # A relay spawn: a pod host's sign-in never serves one.
            return _crew_vault_holds_usable_sign_in() or (
                resolve_kas_route(environ=environ, home=home).bundle
            )
        return resolve_kas_route(environ=environ, home=home).bundle
    except Exception:  # noqa: BLE001 - no usable Crew sign-in keeps kiro-cli's in play
        return False


def bundle_route_lacks_sign_in(
    *,
    environ: Mapping[str, str] | None = None,
    home: Path | None = None,
    pin: str = "",
) -> bool:
    """Whether the next KAS spawn takes the bundle route with no usable Crew sign-in.

    That chat cannot start: the bundle runs no kiro-cli, so Kiro Crew's own
    sign-in is the only one it takes. False in KAS machine mode, where the host's
    token file is the engine's sign-in, where ``agent.kas_api_key_sign_in`` has the
    engine sign in with ``KIRO_API_KEY``, and whenever the answer cannot be worked
    out (an unreadable store, a failed route check), so a guess never asks anyone
    to sign in. *pin* is a Bot's own pin, as :func:`resolve_kas_route` takes it.
    Blocking (vault, kiro-cli store and config reads); never raises.
    """
    try:
        from kiro_crew.agent_sdk.kas_machine import configured_machine_auth

        if configured_machine_auth() is not None:
            return False
        try:
            if _crew_holds_usable_sign_in():
                return False
        except sign_in.SignInError:
            pass  # no usable sign-in: the route decides
        if not resolve_kas_route(environ=environ, home=home, pin=pin).bundle:
            return False
        # agent.kas_api_key_sign_in: the engine signs in with KIRO_API_KEY, so the
        # chat starts. warn=False: the dashboard asks this on a timer.
        from kiro_crew.auth.bridge import api_key_sign_in_applies

        return not api_key_sign_in_applies(os.environ if environ is None else environ, warn=False)
    except Exception:  # noqa: BLE001 - unknown answers False, never a prompt
        return False


def crew_sign_in_lapsed(*, pin: str = "") -> bool:
    """Whether the stored Kiro Crew sign-in a KAS spawn takes does not resolve.

    A stored entry makes every KAS spawn Crew-owned, on the relay too
    (``auth.bridge.vault_holds_identity``), so one that lapsed (expired with nothing
    to renew it, or a renewal Kiro refused once it expired) stops it, and so does one
    that cannot be read: the spawn takes it and fails on it. False in KAS machine
    mode and on a workload-identity host, whose spawns never take it, when
    ``agent.kas_api_key_first`` has the bundle sign in with the key instead, and on any
    other failure. *pin* selects the Bot's route, as in :func:`resolve_kas_route`.
    Blocking (config and vault reads); never raises.
    """
    try:
        from kiro_crew.agent_sdk.kas_machine import configured_machine_auth
        from kiro_crew.auth.bridge import api_key_sign_in_applies, vault_holds_identity

        if configured_machine_auth() is not None:
            return False
        if api_key_sign_in_applies(os.environ, warn=False) and resolve_kas_route(pin=pin).bundle:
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
    """Record and log the route a KAS spawn took.

    Logged at WARNING when the bundle route was chosen automatically and at INFO
    otherwise, once per change of route, so the switch is in the gateway log
    without repeating at every spawn.
    """
    global _LAST_SPAWN_ROUTE
    if route == _LAST_SPAWN_ROUTE:
        return
    _LAST_SPAWN_ROUTE = route
    level = logging.WARNING if route.automatic else logging.INFO
    logger.log(level, "KAS route: %s (%s)", route.name, route.describe())


def last_spawn_route() -> KasRoute | None:
    """The route of the last KAS spawn in this process, or ``None``. No IO."""
    return _LAST_SPAWN_ROUTE
