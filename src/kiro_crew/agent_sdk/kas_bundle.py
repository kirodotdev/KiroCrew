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
    "engine_install_snapshot",
    "ensure_engine_at_startup",
    "engine_spec_permissions_supported",
    "host_pin_version",
    "host_unsupported_reason",
    "install_pinned_engine",
    "installed_engine_label",
    "kas_bundle_route",
    "kas_route",
    "key_preload_path",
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
    floor, then a published build for this OS and architecture, then a build in the
    release pin's matrix (``require_pinned_build``). The one check the backend
    probe, the bundle status and ``doctor`` share. For a caller that
    prints progress before calling it and must refuse first, and for ``doctor``,
    which names the cause instead of a download that is refused every time.
    """
    owner = _owner("install_bundle")
    owner._require_loadable_glibc(None, None)
    owner.host_platform_key()
    owner.host_node_key()
    owner.require_pinned_build()


def host_unsupported_message(detail: str) -> str:
    """``acp.kas_engine_install.host_unsupported_message``, for application code.

    The agent-sdk boundary: code outside ``kiro_crew.acp`` reaches the install's
    wording through here.
    """
    from kiro_crew.acp.kas_engine_install import host_unsupported_message as _message

    return _message(detail)


def unpinned_selection_message(selected: str, pin: str) -> str:
    """``acp.kas_engine_install.unpinned_selection_message``, for application code."""
    from kiro_crew.acp.kas_engine_install import unpinned_selection_message as _message

    return _message(selected, pin)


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


def key_preload_path() -> str:
    """Where a key-signed engine's ``--require`` preload lives, for diagnostics."""
    from kiro_crew.acp.kas_key_preload import preload_path

    return str(preload_path())


def _kas_role_choices() -> list[object] | None:
    """Every configured role's harness (``crewmate_harness.configured_harness_choices``),
    or ``None`` when the config cannot be read. Blocking (reads config)."""
    from kiro_crew.config import KiroCrewConfig
    from kiro_crew.crewmate_harness import configured_harness_choices

    try:
        return configured_harness_choices(KiroCrewConfig.load())
    except Exception:
        return None


def kas_selected_for_a_role() -> bool:
    """Whether any configured role selects KAS, Crew's own engine.

    The main or crewmate backend, a Bot's pin or an enabled failover member
    (``crewmate_harness.configured_harness_choices``). :func:`kas_bundle_route`
    asks about the next MAIN spawn; the readers that report the engine itself
    (``kirocrew doctor``'s KAS section and engine row, the diagnostics bundle's
    ``kas_engine:`` line) ask this instead, so a Claude main beside KAS crewmates
    still reports the engine those crewmates need. Positive: a choice equal to
    ``ACP_BACKEND_KAS``. Unreadable config answers False. Blocking (reads config).
    """
    from kiro_crew.agent_sdk.backends import ACP_BACKEND_KAS

    choices = _kas_role_choices()
    return bool(choices) and any(choice == ACP_BACKEND_KAS for choice in choices or ())


def kas_selected_for_every_role() -> bool:
    """Whether every configured role runs KAS, so nothing spawns on PATH's Node.

    The KAS engine runs the Node its bundle ships; any other role (Claude Code's
    adapter, say) spawns on the Node from PATH. Same read as
    :func:`kas_selected_for_a_role`; unreadable config answers False. Blocking.
    """
    from kiro_crew.agent_sdk.backends import ACP_BACKEND_KAS

    choices = _kas_role_choices()
    return bool(choices) and all(choice == ACP_BACKEND_KAS for choice in choices or ())


def kas_bundle_route() -> bool:
    """Whether the next agent spawn runs Crew's own engine: KAS is the selected harness.

    Every KAS spawn runs Crew's own engine (``acp/kas_route.py``), so the backend
    alone answers. The one predicate the kiro-cli-facing diagnostics share --
    ``kirocrew doctor``, the diagnostics bundle's version line, the gateway
    self-update's ``kiro-cli update`` step and the boot-time version warning -- so
    they agree on when kiro-cli is not part of the installation they describe.
    Positive: ``== ACP_BACKEND_KAS``. Read from the config at call time;
    unreadable config answers False, which keeps every kiro-cli row as it was.
    Blocking (reads config).
    """
    from kiro_crew.agent_sdk.backends import ACP_BACKEND_KAS
    from kiro_crew.config import KiroCrewConfig

    try:
        return KiroCrewConfig.load().agent.acp_backend == ACP_BACKEND_KAS
    except Exception:
        return False


def kas_spawn_takes_bundle(agent: Any, pin: str = "") -> bool:
    """Whether a KAS spawn takes Crew's own engine: always True.

    Kept for the readers that ask about KAS whatever ``agent.acp_backend`` is;
    neither *agent* (``agent.kas_bundle`` is ignored) nor *pin* changes the answer.
    No IO.
    """
    del agent, pin
    return True


def kas_route(
    pin: str = "",
    *,
    environ: Mapping[str, str] | None = None,
    home: Path | None = None,
) -> Any:
    """The route the next KAS spawn takes (``acp.kas_route.KasRoute``): Crew's own engine.

    The arguments are accepted for the callers that pass them; none changes the
    answer. No IO; never raises.
    """
    from kiro_crew.acp.kas_route import resolve_kas_route

    return resolve_kas_route(environ=environ, home=home, pin=pin)


def bundle_route_lacks_sign_in(pin: str = "") -> bool:
    """Whether the next KAS spawn takes the bundle route with no usable Crew sign-in.

    ``acp.kas_route.bundle_route_lacks_sign_in``, for the dashboard; *pin* is a
    Bot's own pin. Blocking; never raises, and False when it cannot be worked out.
    """
    from kiro_crew.acp.kas_route import bundle_route_lacks_sign_in as lacks

    return lacks(pin=pin)


def chat_needs_sign_in() -> bool:
    """Whether a new chat would fail for lack of Kiro Crew's own sign-in.

    True only with KAS as the main harness and the next spawn on the bundle
    route with no usable Crew sign-in and no ``KIRO_API_KEY`` the engine signs in
    with. The gateway decides, so the dashboard never guesses the route. Blocking;
    False when it cannot be worked out.
    """
    from kiro_crew.agent_sdk.backends import ACP_BACKEND_KAS
    from kiro_crew.config.loader import KiroCrewConfig

    try:
        kas = KiroCrewConfig.load().agent.acp_backend == ACP_BACKEND_KAS
    except Exception:  # noqa: BLE001 - unreadable config: no sign-in asked for
        return False
    return kas and bundle_route_lacks_sign_in()


def crew_sign_in_lapsed(pin: str = "") -> bool:
    """Whether the stored Kiro Crew sign-in a KAS spawn takes does not resolve.

    ``acp.kas_route.crew_sign_in_lapsed``, for the dashboard; *pin* is a Bot's own
    pin. Blocking; never raises, and False when it cannot be worked out.
    """
    from kiro_crew.acp.kas_route import crew_sign_in_lapsed as lapsed

    return lapsed(pin=pin)


def crew_sign_in_starts_spawn() -> bool:
    """Whether the next KAS spawn starts on Kiro Crew's usable sign-in alone.

    ``acp.kas_route.crew_sign_in_starts_spawn``, for the dashboard. Blocking
    (vault, config and kiro-cli reads); never raises.
    """
    from kiro_crew.acp.kas_route import crew_sign_in_starts_spawn as starts

    return starts()


def relay_runs_on_kiro_cli_sign_in() -> bool:
    """Whether a KAS session with no Kiro Crew sign-in would run on kiro-cli's own: never.

    No KAS session runs through kiro-cli (``acp/kas_route.py``), so the answer is
    False; kept for the dashboard's sign-in sources. No IO.
    """
    return False


def kiro_cli_api_key_set(environ: Mapping[str, str] | None = None) -> bool:
    """``acp.kas_route.kiro_cli_api_key_set`` on *environ*, this process's environment
    when omitted (the dashboard). Blocking file IO; an unreadable ``.env`` in the
    data home reads as no key.
    """
    from kiro_crew.acp import kas_route

    return kas_route.kiro_cli_api_key_set(os.environ if environ is None else environ)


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
    """Whether Crew's own sign-in can start the relay the last KAS spawn took: ``None``.

    No KAS spawn takes kiro-cli's relay, so there is no relay to answer for; kept
    for the chat recovery's sign-in branch. No IO.
    """
    return None


def relay_takes_crew_sign_in(route: Any) -> bool | None:
    """:func:`last_relay_takes_crew_sign_in` for one *route*: ``None`` on every route."""
    del route
    return None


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
