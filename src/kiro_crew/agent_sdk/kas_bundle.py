"""Kiro Crew's own KAS engine bundle, through the agent-backend boundary.

The install, lookup and pin live in the ACP layer (:mod:`kiro_crew.acp.kas_bundle`,
:mod:`kiro_crew.acp.kas_pin`). Application code -- the ``kirocrew kas`` CLI, the
dashboard handler and ``kirocrew doctor`` -- reaches them through this module,
so the boundary gate sees one surface and the ACP layout stays private. Only
plain data crosses: paths, version strings, the installer's error text.

Importing this module is cheap by design. ``kirocrew``'s argument parser imports
``cli_kas`` while it is built, and the dashboard's route registrar imports the
handler, both before the gateway is ready and whether or not ``agent.kas_bundle``
is on. Only the pin (its constants, an env lookup and the engine's spec
``permissions`` gate) and the stdlib-only ``host_auth`` sign-in wording are imported
eagerly; the installer -- tarfile, zipfile, subprocess, urllib and the data-home resolver --
is imported on the first attribute that needs it, through :func:`__getattr__`
(:pep:`562`), so a disabled bundle route costs the boot path nothing
(``no-new-work-on-gateway-boot-path`` item 5).

The installer's names are resolved on EVERY read, through
``importlib.import_module``, and never cached here: ``sys.modules`` is the one
place the owner is stored, and a memo of it (or of a value read from it) would be
a second one that a purge-and-reimport leaves stale. Writes to those names are
forwarded to the owner for the same reason, so ``monkeypatch.setattr`` through this
module patches what every caller reads and its restore puts back one value in one
place (``test_mirrored_owner_storage``).
"""

from __future__ import annotations

import importlib
import os
import sys
from collections.abc import Callable, Mapping
from types import ModuleType
from typing import TYPE_CHECKING, Any

from kiro_crew.acp import kas_pin as _pin
from kiro_crew.agent_sdk.host_auth import KAS_TERMINAL_SIGN_IN

if TYPE_CHECKING:
    from pathlib import Path

    # The lazy names below, typed for the checker only. Without them mypy reads
    # each one through ``__getattr__``, and in an import cycle it can do that
    # before the hook's own ``-> Any`` is analysed: the call then fails as
    # ``Any? not callable``, but only for runs that reach this module in that
    # order. Nothing here runs, so the lazy import stays lazy. Keep this list
    # equal to ``_OWNED`` (``test_kas_bundle_facade_types_every_owned_name``).
    from kiro_crew.acp.kas_bundle import (  # noqa: F401 - typed re-exports
        KAS_BUNDLE_INSTALL_RECORD_NAME,
        KAS_BUNDLE_MANIFEST_NAME,
        InstalledKasBundle,
        KasBundleError,
        KasBundleManifest,
        KasHostUnsupported,
        fetch_manifest,
        host_node_key,
        host_platform_key,
        install_bundle,
        install_pinned,
        installed_bundle,
        installed_versions,
        kas_engines_root,
        parse_manifest,
        remove_version,
        sweep_stale_staging,
    )

KAS_PIN_VERSION = _pin.KAS_PIN_VERSION
KAS_PIN_AL2_VERSION = _pin.KAS_PIN_AL2_VERSION
KAS_PIN_MANIFEST_SHA256 = _pin.KAS_PIN_MANIFEST_SHA256
KAS_PIN_MANIFESTS = _pin.KAS_PIN_MANIFESTS
KAS_SPEC_PERMISSIONS_MIN_ENGINE_VERSION = _pin.KAS_SPEC_PERMISSIONS_MIN_ENGINE_VERSION
KAS_VERSION_OVERRIDE_ENV = _pin.KAS_VERSION_OVERRIDE_ENV
pinned_version = _pin.pinned_version
host_pin_version = _pin.host_pin_version
engine_spec_permissions_supported = _pin.engine_spec_permissions_supported

#: Attribute -> the dotted name of the module that owns it. Names, not modules: the
#: owner is looked up in ``sys.modules`` on each read (see the module docstring).
_OWNED: dict[str, str] = {
    name: "kiro_crew.acp.kas_bundle"
    for name in (
        "KAS_BUNDLE_INSTALL_RECORD_NAME",
        "KAS_BUNDLE_MANIFEST_NAME",
        "InstalledKasBundle",
        "KasBundleError",
        "KasBundleManifest",
        "KasHostUnsupported",
        "parse_manifest",
        "fetch_manifest",
        "host_node_key",
        "host_platform_key",
        "install_bundle",
        "install_pinned",
        "installed_bundle",
        "installed_versions",
        "kas_engines_root",
        "remove_version",
        "sweep_stale_staging",
    )
}

__all__ = [
    "KAS_BUNDLE_SIGN_IN_REMEDY",
    "KAS_PIN_AL2_VERSION",
    "KAS_PIN_MANIFEST_SHA256",
    "KAS_PIN_MANIFESTS",
    "KAS_PIN_VERSION",
    "KAS_SPEC_PERMISSIONS_MIN_ENGINE_VERSION",
    "KAS_VERSION_OVERRIDE_ENV",
    "bundle_spawn_argv",
    "crew_sign_in_moves_to_bundle",
    "engine_install_snapshot",
    "ensure_engine_at_startup",
    "engine_spec_permissions_supported",
    "host_pin_version",
    "host_unsupported_reason",
    "install_pinned_engine",
    "installed_engine_label",
    "kas_bundle_route",
    "kas_route",
    "kas_spawn_takes_bundle",
    "last_kas_route",
    "last_relay_takes_crew_sign_in",
    "pinned_version",
    "relay_takes_crew_sign_in",
    "require_loadable_host",
    "sha256_bytes",
    "sha256_file",
    *sorted(_OWNED),
]

#: How a bundle-route host signs in, as ``kirocrew doctor`` prints it. kiro-cli is
#: never the owner there, so the remedy names only Crew's own sign-in.
KAS_BUNDLE_SIGN_IN_REMEDY = (
    f"{KAS_TERMINAL_SIGN_IN}, then send your message again. kiro-cli is not used on this route."
)


def _owner(name: str) -> ModuleType:
    """The module that defines *name*, imported on first use and read from
    ``sys.modules`` on every later one."""
    return importlib.import_module(_OWNED[name])


def __getattr__(name: str) -> Any:
    """Read an installer name from the module that owns it (:pep:`562`)."""
    if name not in _OWNED:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    return getattr(_owner(name), name)


class _ReExportModule(ModuleType):
    """Forward a write to an installer name to its owner.

    Binding it here instead would shadow the owner for the life of the process,
    because ``__getattr__`` runs only for a name this module does not hold; the
    forwarded write leaves one value for a test harness to remember and put back.
    """

    def __setattr__(self, name: str, value: Any) -> None:
        if name in _OWNED:
            setattr(_owner(name), name, value)
        else:
            super().__setattr__(name, value)

    def __delattr__(self, name: str) -> None:
        if name in _OWNED:
            delattr(_owner(name), name)
        else:
            super().__delattr__(name)


sys.modules[__name__].__class__ = _ReExportModule


def __dir__() -> list[str]:
    return sorted(set(globals()) | set(_OWNED))


def sha256_file(path: Path) -> str:
    """Hex sha256 of a file, for comparing a local manifest against the pin."""
    return _owner("installed_bundle")._sha256_file(path)


def require_loadable_host() -> None:
    """Raise ``KasHostUnsupported`` when the engine cannot run on this host.

    The local checks :func:`install_bundle` runs before any transfer: the glibc
    floor, then a published build for this OS and architecture. For a caller that
    prints progress before calling it and must refuse first, and for ``doctor``,
    which names the cause instead of a download that is refused every time.
    """
    owner = _owner("install_bundle")
    owner._require_loadable_glibc(None, None)
    owner.host_platform_key()
    owner.host_node_key()


def host_unsupported_reason() -> str:
    """Why the engine cannot run on this host, as the install would refuse; ``''`` when it can.

    The same text a refused install reports, so the dashboard can say it before
    anyone presses Install, and offer no Install or Retry on a host where every
    attempt is refused.
    """
    from kiro_crew.acp.kas_engine_install import host_unsupported_message

    try:
        require_loadable_host()
    except _owner("KasHostUnsupported").KasHostUnsupported as exc:
        return host_unsupported_message(str(exc))
    return ""


def sha256_bytes(data: bytes) -> str:
    """Hex sha256 of bytes already read, so a caller verifies the buffer it parses."""
    import hashlib

    return hashlib.sha256(data).hexdigest()


def bundle_spawn_argv(installed: InstalledKasBundle) -> list[str]:
    """The exact argv the harness spawns for *installed*, for diagnostics."""
    from kiro_crew.acp.kas_transport import build_kas_bundle_argv

    return build_kas_bundle_argv(
        str(installed.node_bin), str(installed.acp_server), environ=os.environ
    )


def kas_operator_override(binary: str, environ: Mapping[str, str]) -> bool:
    """Whether the KAS harness treats *binary* as the operator's ``KIROCREW_KIRO_BIN``.

    The harness's own rule (``KasHarness.resolve_spawn`` never swaps that binary
    for its ``kiro-cli-chat`` sibling), read at call time, so ``kirocrew doctor``
    predicts the relay spawn with the same comparison instead of a copy.
    """
    from kiro_crew.acp.harness.kas import _is_operator_override

    return _is_operator_override(binary, environ)


def kas_bundle_route() -> bool:
    """Whether the next agent spawn runs Crew's own engine: KAS selected AND the bundle route.

    The bundle route is ``agent.kas_bundle`` on, or the automatic switch when
    kiro-cli's relay cannot run here (:func:`kas_route`, ``acp/kas_route.py``).

    The one predicate the kiro-cli-facing diagnostics share -- ``kirocrew doctor``,
    the diagnostics bundle's version line, the gateway self-update's ``kiro-cli
    update`` step and the boot-time version warning -- so they agree on when
    kiro-cli is not part of the installation they describe. Positive on both
    halves: ``agent.kas_bundle`` alone says nothing when another harness is
    selected (that harness may well be kiro-cli), and the backend alone is the
    relay route, which IS kiro-cli. Read from the config at call time, never
    remembered: a CLI command loads it once, and the gateway's unattended
    callers run rarely enough that a reload costs nothing. Unreadable config
    reads as the relay route, the answer that keeps every kiro-cli row as it
    was. Blocking (reads config); the gateway's paths call it off the loop.
    """
    from kiro_crew.agent_sdk.backends import ACP_BACKEND_KAS
    from kiro_crew.config import KiroCrewConfig

    try:
        agent = KiroCrewConfig.load().agent
        return agent.acp_backend == ACP_BACKEND_KAS and kas_spawn_takes_bundle(agent)
    except Exception:
        return False


def kas_spawn_takes_bundle(agent: Any, pin: str = "") -> bool:
    """The route half of :func:`kas_bundle_route`, over a loaded ``agent`` section.

    ``agent.kas_bundle`` on, or the automatic switch (:func:`kas_route`). No backend
    half, for readers that ask about KAS whatever ``agent.acp_backend`` is. The flag
    is read off the caller's section first, so a switch that is on answers without
    resolving kiro-cli. *pin* is the session's own Bot pin, as :func:`kas_route`
    takes it. Blocking, as :func:`kas_route` is.
    """
    return bool(getattr(agent, "kas_bundle", False)) or bool(kas_route(pin).bundle)


def kas_route(
    pin: str = "",
    *,
    environ: Mapping[str, str] | None = None,
    home: Path | None = None,
) -> Any:
    """The route the next KAS spawn takes, computed fresh (``acp.kas_route.KasRoute``).

    The bundle route is taken when ``agent.kas_bundle`` is on, or automatically
    when kiro-cli's relay cannot run on this host. ``environ`` and ``home`` default
    to the process's own. Blocking (reads config, resolves kiro-cli, reads the
    sign-in stores); never raises.
    """
    from kiro_crew.acp.kas_route import resolve_kas_route

    return resolve_kas_route(environ=environ, home=home, pin=pin)


def route_chosen_by_sharing_preview(route: Any) -> bool:
    """Whether *route* (a :func:`kas_route` answer) is the ACP runtime sharing
    preview's pick of the bundle, with ``agent.kas_bundle`` off. No IO."""
    from kiro_crew.acp.kas_route import REASON_SHARING_PREVIEW

    return bool(getattr(route, "bundle", False)) and (
        getattr(route, "reason", "") == REASON_SHARING_PREVIEW
    )


def bundle_route_lacks_sign_in(pin: str = "") -> bool:
    """Whether the next KAS spawn takes the bundle route with no usable Crew sign-in.

    ``acp.kas_route.bundle_route_lacks_sign_in``, for the dashboard; *pin* is a
    Bot's own pin. Blocking; never raises, and False when it cannot be worked out.
    """
    from kiro_crew.acp.kas_route import bundle_route_lacks_sign_in as lacks

    return lacks(pin=pin)


def crew_sign_in_lapsed() -> bool:
    """Whether the stored Kiro Crew sign-in a KAS spawn takes does not resolve.

    ``acp.kas_route.crew_sign_in_lapsed``, for the dashboard. Blocking; never
    raises, and False when it cannot be worked out.
    """
    from kiro_crew.acp.kas_route import crew_sign_in_lapsed as lapsed

    return lapsed()


def crew_sign_in_moves_to_bundle() -> bool:
    """Whether signing in to Kiro Crew once would move new KAS chats onto its engine.

    ``acp.kas_route.crew_sign_in_moves_to_bundle``, for the dashboard. Blocking;
    never raises, and False when it cannot be worked out.
    """
    from kiro_crew.acp.kas_route import crew_sign_in_moves_to_bundle as moves

    return moves()


def crew_sign_in_starts_spawn() -> bool:
    """Whether the next KAS spawn starts on Kiro Crew's usable sign-in alone.

    ``acp.kas_route.crew_sign_in_starts_spawn``, for the dashboard. Blocking
    (vault, config and kiro-cli reads); never raises.
    """
    from kiro_crew.acp.kas_route import crew_sign_in_starts_spawn as starts

    return starts()


def relay_runs_on_kiro_cli_sign_in() -> bool:
    """Whether a KAS session with no Kiro Crew sign-in would run on kiro-cli's own.

    ``acp.kas_route.relay_runs_on_kiro_cli_sign_in`` on this process's environment,
    for the dashboard. Blocking (config and kiro-cli reads); never raises.
    """
    from pathlib import Path

    from kiro_crew.acp.kas_route import relay_runs_on_kiro_cli_sign_in as runs

    return runs(environ=os.environ, home=Path.home())


def kiro_cli_api_key_set(environ: Mapping[str, str] | None = None) -> bool:
    """``acp.kas_route.kiro_cli_api_key_set`` on *environ*, this process's environment
    when omitted (the dashboard). Blocking file IO; raises when the data home's
    ``.env`` cannot be read.
    """
    from kiro_crew.acp import kas_route

    return kas_route.kiro_cli_api_key_set(os.environ if environ is None else environ)


def api_key_state(*, warn: bool = True) -> tuple[bool, bool]:
    """``(in_use, ignored)``: what a set ``KIRO_API_KEY`` does for a new chat on Crew's own engine.

    *in_use*: the engine signs in with the key (``agent.kas_api_key_sign_in``, see
    :func:`kiro_crew.auth.bridge.api_key_sign_in_applies`), so the chat starts with no
    Kiro Crew sign-in. *ignored*: the key is set and the engine is started without it.
    Both False with no key, off KAS or the bundle route, in KAS machine mode (the
    engine reads its own credential file), and when it cannot be worked out. Only
    whether a key is set is read here, never its value. Read by the dashboard and by
    ``kirocrew kas logout``, on this process's environment. ``warn=False`` is for a
    caller that asks on a timer. Blocking.
    """
    from kiro_crew.agent_sdk import kas_machine
    from kiro_crew.agent_sdk.backends import ACP_BACKEND_KAS
    from kiro_crew.auth.bridge import api_key_sign_in_applies
    from kiro_crew.config.loader import KiroCrewConfig

    try:
        on_engine = (
            kiro_cli_api_key_set()
            and KiroCrewConfig.load().agent.acp_backend == ACP_BACKEND_KAS
            and kas_machine.configured_machine_auth() is None
            and kas_route().bundle
        )
        if not on_engine:
            return False, False
        in_use = api_key_sign_in_applies(os.environ, warn=warn)
        return in_use, not in_use
    except Exception:  # noqa: BLE001 - unknown says nothing about a key
        return False, False


def kiro_cli_identity_store_is_relocated() -> bool:
    """Whether kiro-cli's live store is outside the fixed home anchor.

    Uses the launch check at call time without reading any redirected store.
    """
    from pathlib import Path

    from kiro_crew.kiro_prerequisite import identity_store_is_relocated

    return identity_store_is_relocated(sys.platform, Path.home(), dict(os.environ))


def kiro_cli_signed_out() -> bool:
    """``acp.kas_route.kiro_cli_signed_out`` on this process's environment, for the
    dashboard: True only when kiro-cli's own sign-in is proven absent. Blocking file IO.
    """
    from pathlib import Path

    from kiro_crew.acp import kas_route

    return kas_route.kiro_cli_signed_out(environ=os.environ, home=Path.home())


def last_relay_takes_crew_sign_in() -> bool | None:
    """Whether Crew's own sign-in can start the relay the last KAS spawn took.

    ``None`` when the last spawn took no relay (none yet, or the bundle). A relay
    pinned to kiro-cli's launcher runs on kiro-cli's sign-in alone unless Crew's
    vault answers it too (``crew_auth``); any other relay takes either sign-in.
    """
    from kiro_crew.acp.kas_route import last_spawn_route

    return relay_takes_crew_sign_in(last_spawn_route())


def relay_takes_crew_sign_in(route: Any) -> bool | None:
    """:func:`last_relay_takes_crew_sign_in` for one *route*, such as the one a
    failing runtime's own sign-in sentence names (``host_auth.kas_sentence_route``)."""
    from kiro_crew.acp.kas_route import REASON_KIRO_CLI_LAUNCHER

    if route is None or route.bundle:
        return None
    return route.reason != REASON_KIRO_CLI_LAUNCHER or route.crew_auth


def last_kas_route() -> dict[str, Any] | None:
    """The route the last KAS spawn in this process took, as plain data, or ``None``."""
    from kiro_crew.acp.kas_route import last_spawn_route

    route = last_spawn_route()
    return None if route is None else route.as_dict()


def engine_install_snapshot() -> dict[str, Any]:
    """The gateway's engine install state: ``running``, ``done``, ``total``, ``error``."""
    from kiro_crew.acp.kas_engine_install import install_snapshot

    return install_snapshot()


def install_pinned_engine(
    base_url: str, *, caller: str, on_progress: ProgressCallback | None = None
) -> InstalledKasBundle:
    """Install the pinned engine through the gateway's one-at-a-time installer."""
    from kiro_crew.acp.kas_engine_install import install_pinned_engine as _install

    return _install(base_url, caller=caller, on_progress=on_progress)


def ensure_engine_at_startup() -> None:
    """Install this release's pinned engine at gateway start when no root has it."""
    from kiro_crew.acp.kas_engine_startup import ensure_engine_at_startup as _ensure

    _ensure()


def installed_engine_label() -> str | None:
    """``KAS <version>, Node <version>`` for the engine the bundle route runs, or ``None``.

    ``None`` when nothing is installed for the pinned version (or the lookup
    failed): the caller prints the install command, not a version. One spelling
    for every row that names the engine in the place the relay route gives to
    kiro-cli's version -- doctor's Connectivity row and the diagnostics bundle's
    ``versions.txt`` -- so the two cannot describe one engine two ways.
    """
    try:
        installed = _owner("installed_bundle").installed_bundle()
    except Exception:
        return None
    if installed is None:
        return None
    return f"KAS {installed.version}, Node {installed.node_version or '?'}"


ProgressCallback = Callable[[str, int, int], Any]
