"""Central execution boundary for App Kit apps.

App admission and governance decide which apps may be installed or activated.
This module answers the separate runtime question: whether executable code from
an admitted app may run in the gateway's trust domain.  Keeping that decision in
one place prevents Python hooks, backend processes, and manifest shell commands
from drifting to different defaults.
"""

from __future__ import annotations

import copy
import json
import logging
import re
import threading
from collections.abc import Iterator
from pathlib import Path
from typing import Any

from kiro_crew.sel import sel

logger = logging.getLogger(__name__)

_BUILTINS_DIR = (Path(__file__).resolve().parent / "builtins").resolve()
_ALLOW_ALL_SETTING_PATH = "agent.apps_allow_third_party"
_TRUST_SETTING_PATH = "agent.apps_trusted"
_TRUST_REPOSITORIES_SETTING_PATH = "agent.apps_trusted_repositories"

# App names admissible as a per-app trust grant. Deliberately the same shape the
# dashboard's app routes accept, so a grant can only ever name a real app: no
# wildcard, no separator, no traversal, no empty string. The length cap is a DoS
# bound, not a naming rule: this set is rebuilt on EVERY execution decision (each
# hook load, backend spawn, bridge registration and boot-reconcile iteration), so
# an unbounded entry — or an unbounded list — turns a hand-edited config into a
# per-decision cost. Real app names are kebab-case and short.
_MAX_GRANT_NAME_LEN = 128
_MAX_GRANT_ENTRIES = 512
APP_NAME_RE = re.compile(rf"[a-z0-9][a-z0-9_-]{{0,{_MAX_GRANT_NAME_LEN - 1}}}")

#: Longest ``installedAt`` a record that names an install keeps; an ISO timestamp is
#: far shorter. The value comes from the app's own ``installed.json``.
INSTALLED_AT_MAX_CHARS = 64


class UnreadDenial(str):
    """A refusal made because something could not be read: the app's install record, the
    settings that hold the owner's trust, or the app admission policy.

    It refuses like any other. The owner took nothing away, so whoever removes the app's
    agent specs because of it copies them first (``bridges_agents._deregister_agents``).
    The read that failed makes it, because a later one can work.
    """


def _builtin_manifest_sources() -> tuple[Path, ...]:
    """Return resolved builtin-manifest roots from core and the active edition.

    The platform seam is imported lazily because ``apps.manager`` imports this
    module while the platform graph is still being composed. A missing or
    unreadable edition source is omitted (fail-closed for that source); it can
    never widen provenance to a mutable installed-app directory. The sources are
    asked for on every call. Inside one walk (``gate_walk``), and inside one pass over
    the installed apps, the same sources are resolved once.
    """
    from kiro_crew.build_reuse import BUILTIN_SOURCES, reuse  # noqa: PLC0415 - as below
    from kiro_crew.gate_walk import walk_answer  # noqa: PLC0415 - kept out of the imports

    sources: list[Path] = [_BUILTINS_DIR]
    try:
        from kiro_crew.platform import current_context

        sources.extend(Path(source) for source in current_context().apps_loader.manifest_sources())
    except Exception:  # noqa: BLE001 - unavailable composition must not admit code
        logger.debug("edition builtin manifest sources unavailable", exc_info=True)
    named = tuple(sources)

    def resolved() -> tuple[Path, ...]:
        # One pass over every app asks this several times per app (``build_reuse``), and
        # the folders are the installed Kiro Crew's own.
        return reuse((BUILTIN_SOURCES, named), lambda: _resolved_sources(named), weight=len)

    return walk_answer(("builtin-sources", named), map(str, named), resolved)


def _resolved_sources(sources: tuple[Path, ...]) -> tuple[Path, ...]:
    """The folders *sources* lead to, each once, without the ones that are not there."""
    roots: list[Path] = []
    seen: set[Path] = set()
    for source in sources:
        try:
            root = source.resolve(strict=True)
        except (OSError, ValueError):
            continue
        if not root.is_dir() or root in seen:
            continue
        seen.add(root)
        roots.append(root)
    return tuple(roots)


def shipped_builtin_app_root(app_name: str) -> Path | None:
    """Return the immutable package directory that ships ``app_name``.

    The package ``app.json`` is authoritative: a directory without a valid shipped
    manifest is not a builtin even when its name resembles one. Installed metadata
    can only REMOVE that provenance, never grant it: when the wheel copy of the
    app is released (``builtin_adoption.builtin_released``: the record was adopted
    from its own repository, or uninstalled after that) there is no shipped root,
    so every root chooser resolves the data-home tree instead.
    """
    for root, name in _shipped_builtin_apps():
        if name == app_name:
            return None if _wheel_copy_released(app_name) else root
    return None


_released_guard = threading.local()


def _wheel_copy_released(app_name: str) -> bool:
    """``builtin_released(app_name)``, False when that call raises or re-enters."""
    if getattr(_released_guard, "active", False):
        return False
    _released_guard.active = True
    try:
        from kiro_crew.apps.builtin_adoption import builtin_released

        return builtin_released(app_name)
    except Exception:  # noqa: BLE001 - an unanswerable question keeps today's root
        logger.debug("builtin release check failed", exc_info=True)
        return False
    finally:
        _released_guard.active = False


def shipped_builtin_app_name_at(path: Path) -> str | None:
    """Return the manifest name of the shipped builtin whose root holds *path*.

    *path* must already be resolved. A package directory need not match its
    manifest name (``my_app`` ships ``my-app``), so a
    caller holding a path inside a package asks here instead of reading the
    directory name.
    """
    for root, name in _shipped_builtin_apps():
        if path == root or root in path.parents:
            return name
    return None


#: The last scan: ``(stamp of the sources it read, the pairs it found)``.
_shipped_cache: tuple[tuple[tuple[Path, int, int], ...], tuple[tuple[Path, str], ...]] | None = None


def _sources_stamp(sources: tuple[Path, ...]) -> tuple[tuple[Path, int, int], ...]:
    """Each source with its directory's inode and mtime, so an added or removed app shows."""
    stamp = []
    for source in sources:
        try:
            st = source.stat()
        except OSError:
            continue
        stamp.append((source, st.st_ino, st.st_mtime_ns))
    return tuple(stamp)


def invalidate_shipped_builtin_apps() -> None:
    """Forget the last scan of the shipped builtins; the next ask scans again."""
    global _shipped_cache
    _shipped_cache = None


def _shipped_builtin_apps() -> Iterator[tuple[Path, str]]:
    """Yield ``(resolved root, manifest name)`` for every shipped builtin.

    Asked once per installed app on every agent-owner lookup, so the scan (a
    resolve and a manifest read per builtin) is kept. It is scanned again when a
    source directory's inode or mtime moves, when the sources themselves change,
    and after :func:`invalidate_shipped_builtin_apps` (app install, update,
    uninstall and builtin registration call it).
    """
    global _shipped_cache
    stamp = _sources_stamp(_builtin_manifest_sources())
    cached = _shipped_cache
    if cached is None or cached[0] != stamp:
        cached = (stamp, tuple(_scan_shipped_builtin_apps(tuple(s for s, _, _ in stamp))))
        _shipped_cache = cached
    return iter(cached[1])


def _scan_shipped_builtin_apps(sources: tuple[Path, ...]) -> Iterator[tuple[Path, str]]:
    """Read every shipped builtin under *sources* from disk."""
    for source in sources:
        try:
            entries = sorted(source.iterdir())
        except OSError:
            continue

        for entry in entries:
            try:
                root = entry.resolve(strict=True)
                if not root.is_dir() or not root.is_relative_to(source):
                    continue
                manifest_path = (root / "app.json").resolve(strict=True)
                if not manifest_path.is_file() or not manifest_path.is_relative_to(root):
                    continue
                manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
            except (OSError, UnicodeError, json.JSONDecodeError):
                continue
            if isinstance(manifest, dict) and isinstance(manifest.get("name"), str):
                yield root, manifest["name"]


def builtin_app_names() -> frozenset[str]:
    """First-party app names: shipped-manifest provenance AND a builtin-owned install.

    A name qualifies only when BOTH hold:

    1. A shipped ``app.json`` declares it — the SAME manifest sources as
       :func:`shipped_builtin_app_root` (core ``builtins/`` plus any
       edition/companion source via the platform ``apps_loader``). This says the
       app *could* be first party.
    2. Its active ``installed.json`` record is builtin-owned
       (:func:`manager.builtin_owns_installed`). This proves the builtin
       actually occupies the slot rather than a user-installed app that shares
       the name and made the builtin registration *stand down*
       (see :func:`manager.register_builtin_apps`). A shadowing third-party app,
       or a missing/unreadable record, is excluded.

    ``installed.json`` is consulted ONLY to REMOVE trust, never to widen it: a
    name absent from every shipped manifest can never enter this set regardless
    of installed metadata, so a mutable record cannot forge first-party
    provenance. The gate's sole consumer therefore auto-approves an app's calls
    to its own MCP server only when that app is genuinely the shipped builtin —
    not a user app that merely shadows a builtin name.

    Does filesystem I/O (dir scan + manifest reads + one installed-record read
    per candidate); callers run it off the event loop. A source that fails
    to read is skipped, and an unreadable installed record drops just that name
    (fail-closed) — neither ever widens provenance.
    """
    candidates: set[str] = set()
    for source in _builtin_manifest_sources():
        try:
            entries = sorted(source.iterdir())
        except OSError:
            continue
        for entry in entries:
            try:
                root = entry.resolve(strict=True)
                if not root.is_dir() or not root.is_relative_to(source):
                    continue
                manifest_path = (root / "app.json").resolve(strict=True)
                if not manifest_path.is_file() or not manifest_path.is_relative_to(root):
                    continue
                manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
            except (OSError, UnicodeError, json.JSONDecodeError):
                continue
            if isinstance(manifest, dict):
                name = manifest.get("name")
                if isinstance(name, str) and name:
                    candidates.add(name)

    # Narrow shipped-manifest candidates to those whose ACTIVE install is
    # builtin-owned, so a user app shadowing a builtin's name is NOT trusted as
    # first party. Deferred import: manager imports this module at load time, so
    # the reverse edge must resolve lazily (manager is fully imported by the
    # time this runs, off the event loop, at gateway boot).
    from kiro_crew.apps.manager import builtin_owns_installed

    return frozenset(name for name in candidates if builtin_owns_installed(name))


def is_builtin_app_name(app_name: str) -> bool:
    """Whether *app_name* is in :func:`builtin_app_names`, for a caller with one name.

    The same two conditions, asked about that name alone: a shipped manifest declares it
    (the kept scan, :func:`_shipped_builtin_apps`) and its active record is
    builtin-owned.
    """
    if not any(name == app_name for _, name in _shipped_builtin_apps()):
        return False
    # Deferred import, for the reason in builtin_app_names.
    from kiro_crew.apps.manager import builtin_owns_installed

    return builtin_owns_installed(app_name)


def builtin_app_mcp_servers() -> frozenset[str]:
    """Canonical ``<app>:<server>`` names DECLARED in shipped builtin manifests.

    For each first-party manifest (the SAME sources as :func:`builtin_app_names`)
    whose active install is builtin-owned, emit ``f"{name}:{server}"`` for every
    key in its ``mcpServers``. This is the IMMUTABLE set of app-own MCP servers:
    the gate's app-own-server auto-approve requires membership here so it trusts
    only a server the app's SHIPPED manifest declares — never an arbitrary
    ``<app>:``-prefixed entry that landed in the mutable global MCP config (which
    ``bridges._own_mcp_servers`` injects into the agent by prefix). Narrowed to
    builtin-owned installs exactly like :func:`builtin_app_names`, so a shadowing
    user app cannot contribute declared servers.

    The keys of :func:`_builtin_app_mcp_server_configs`, the one enumeration
    :func:`builtin_app_host_cli_mcp_launches` also reads, so the two can never
    disagree on which servers are shipped. Filesystem I/O; callers run it off
    the event loop. A source or manifest that fails to read is skipped
    (fail-closed), never widening the trusted set. An adopted former builtin's
    servers are never here: the gate's refresh adds the ones that keep the gate grant
    from ``builtin_adoption_gate``, so the host-CLI launches stay builtin-only.
    """
    return frozenset(_builtin_app_mcp_server_configs())


def _builtin_app_mcp_server_configs() -> dict[str, tuple[str, object]]:
    """Map ``"<app>:<server>"`` to ``(app_name, cfg)`` for shipped builtin servers.

    Enumerates its own manifest loop (mirroring :func:`builtin_app_names`) rather
    than sharing state with it, to keep that security-sensitive function
    untouched. Every key is a server a shipped, builtin-owned manifest declares,
    and ``cfg`` is its raw ``mcpServers`` value, unvalidated, so each caller
    applies its own narrowing on top.
    """
    # Deferred import: manager imports this module at load time (see
    # builtin_app_names), so the reverse edge resolves lazily.
    from kiro_crew.apps.manager import builtin_owns_installed

    servers: dict[str, tuple[str, object]] = {}
    owned: dict[str, bool] = {}
    for source in _builtin_manifest_sources():
        try:
            entries = sorted(source.iterdir())
        except OSError:
            continue
        for entry in entries:
            try:
                root = entry.resolve(strict=True)
                if not root.is_dir() or not root.is_relative_to(source):
                    continue
                manifest_path = (root / "app.json").resolve(strict=True)
                if not manifest_path.is_file() or not manifest_path.is_relative_to(root):
                    continue
                manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
            except (OSError, UnicodeError, json.JSONDecodeError):
                continue
            if not isinstance(manifest, dict):
                continue
            name = manifest.get("name")
            mcp_servers = manifest.get("mcpServers")
            if not (isinstance(name, str) and name and isinstance(mcp_servers, dict)):
                continue
            if name not in owned:
                owned[name] = builtin_owns_installed(name)
            if not owned[name]:
                continue
            for server_name, cfg in mcp_servers.items():
                if isinstance(server_name, str) and server_name:
                    servers[f"{name}:{server_name}"] = (name, cfg)
    return servers


def builtin_app_host_cli_mcp_launches() -> dict[str, tuple[str, tuple[str, ...]]]:
    """Builtin app MCP servers that run the gateway's OWN code, with their shipped args.

    Maps ``"<app>:<server>"`` to ``(app_name, args)`` for every server a shipped,
    builtin-owned manifest declares as ``command: "kirocrew"`` (the host CLI) with
    a list of string ``args`` and no ``url``. Those are the app servers
    ``bridges._pin_host_cli_command`` pins to this gateway's interpreter, so they
    are Kiro Crew's own process exactly as the managed ``kirocrew-*`` servers are,
    and the only app servers a per-session identity element may be built for.

    The launch comes from the IMMUTABLE manifest, never from the mutable global
    MCP config or an agent spec, so a hand-edited ``mochi:mochi`` entry naming a
    different program cannot obtain the element (and with it the session token).
    An app shipping its own binary is not the gateway's code and is left out.

    Filters :func:`_builtin_app_mcp_server_configs`, the same enumeration
    :func:`builtin_app_mcp_servers` takes its keys from, so every launch is by
    construction a server that function trusts. Same sources, same
    builtin-owned narrowing, same fail-closed skips.
    """
    launches: dict[str, tuple[str, tuple[str, ...]]] = {}
    for key, (name, cfg) in _builtin_app_mcp_server_configs().items():
        if not isinstance(cfg, dict):
            continue
        if cfg.get("command") != "kirocrew" or "url" in cfg:
            continue
        args = cfg.get("args") or []
        if not isinstance(args, list) or not all(isinstance(a, str) for a in args):
            continue
        launches[key] = (name, tuple(args))
    return launches


def builtin_app_agents(adopted: frozenset[str] = frozenset()) -> dict[str, str]:
    """Map each agent DECLARED by a shipped builtin manifest to its owning app.

    For every first-party manifest (the SAME sources and builtin-owned-install
    narrowing as :func:`builtin_app_names`, plus each app in *adopted*: a former
    built-in adopted from its pin whose record keeps the gate's own-server trust or
    whose wheel copy declares agent tools, named by ``builtin_adoption_gate``), read
    each entry of its ``agents`` list and map that agent's declared ``name`` to the
    app that ships it. Both
    the bare name and the ``f"{app}--{agent}"`` link form (the filename
    ``bridges._safe_link_name`` registers it under) are emitted, because a chat
    slot may carry either spelling depending on which surface bound it; both are
    derived from the same IMMUTABLE manifest and identify the same app agent.

    This exists so the PreToolUse gate can recover an app identity for a slot
    that has none. ``Slot._app`` is set from the request's AUTHENTICATED app
    scope, so a builtin whose UI is not an app iframe — e.g. an Electron window
    authenticating with the dashboard session cookie — creates its slot with an
    empty ``_app`` and its calls to its OWN MCP server never satisfy the
    app-own-server auto-approve. Deriving the owner from the agent restores that
    intra-app UX without trusting anything the client sent: the mapping comes
    only from shipped manifests, exactly like :func:`builtin_app_mcp_servers`. The
    gate's ``app-own-tools`` row reads the same map to know an app's own agent
    (``own_agent_tools.gate_grants``).

    An agent name declared by MORE than one app is dropped entirely rather than
    resolved arbitrarily — ambiguous provenance must not grant either app's
    identity (fail-closed). Filesystem I/O (manifest + one read per declared
    agent file); callers run it off the event loop. A source, manifest, or
    agent file that fails to read is skipped, never widening the mapping.

    An app in *adopted* whose wheel copy a release deleted maps the agent names its
    pin row froze from that copy (``builtin_adoption_baseline.AGENT_NAMES_KEY``, what
    :func:`declared_agent_names` read there), under the same ambiguity rule; with no
    frozen names it maps none.
    """
    # Deferred import: manager imports this module at load time (see
    # builtin_app_names), so the reverse edge resolves lazily.
    from kiro_crew.apps.manager import builtin_owns_installed

    mapping: dict[str, str] = {}
    ambiguous: set[str] = set()
    owned: dict[str, bool] = {}
    shipped: set[str] = set()

    def _map(app: str, agent_name: str) -> None:
        for key in (agent_name, f"{app}--{agent_name}"):
            if mapping.get(key, app) != app:
                ambiguous.add(key)
            mapping[key] = app

    for source in _builtin_manifest_sources():
        try:
            entries = sorted(source.iterdir())
        except OSError:
            continue
        for entry in entries:
            try:
                root = entry.resolve(strict=True)
                if not root.is_dir() or not root.is_relative_to(source):
                    continue
                manifest_path = (root / "app.json").resolve(strict=True)
                if not manifest_path.is_file() or not manifest_path.is_relative_to(root):
                    continue
                manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
            except (OSError, UnicodeError, json.JSONDecodeError):
                continue
            if not isinstance(manifest, dict):
                continue
            name = manifest.get("name")
            if isinstance(name, str) and name:
                shipped.add(name)
            if not (isinstance(name, str) and name and isinstance(manifest.get("agents"), list)):
                continue
            if name not in owned:
                owned[name] = name in adopted or builtin_owns_installed(name)
            if not owned[name]:
                continue
            for agent_name in declared_agent_names(root, manifest):
                _map(name, agent_name)
    if adopted - shipped:
        from kiro_crew.apps.builtin_adoption_baseline import AGENT_NAMES_KEY
        from kiro_crew.apps.builtin_adoption_pins import adoption_pin, frozen_limit_input

        for name in sorted(adopted - shipped):
            frozen = frozen_limit_input(adoption_pin(name), AGENT_NAMES_KEY)
            for agent_name in frozen if isinstance(frozen, list) else ():
                if isinstance(agent_name, str) and agent_name:
                    _map(name, agent_name)
    for key in ambiguous:
        mapping.pop(key, None)
    return mapping


def declared_agent_names(root: Path, manifest: dict[str, object]) -> list[str]:
    """The ``name`` of each agent file *manifest*'s ``agents`` lists, read inside *root*.

    *root* is the resolved app root the manifest ships in. What
    :func:`builtin_app_agents` maps for a shipped app, and what a pin row freezes from
    a wheel copy a release deletes (``builtin_adoption_baseline.freeze_deleted_copy``).
    An entry that is not a file inside *root*, or does not read as an object with a
    name, names nothing.
    """
    agents = manifest.get("agents")
    names: list[str] = []
    for rel in agents if isinstance(agents, list) else ():
        if not isinstance(rel, str) or not rel:
            continue
        try:
            # Confine the declared path to the app root: a manifest is
            # immutable shipped data, but resolving before the
            # containment check keeps a symlinked entry from reading an
            # agent file outside the app it claims to ship.
            agent_path = (root / rel).resolve(strict=True)
            if not agent_path.is_file() or not agent_path.is_relative_to(root):
                continue
            agent_doc = json.loads(agent_path.read_text(encoding="utf-8"))
        except (OSError, UnicodeError, ValueError):
            continue
        if not isinstance(agent_doc, dict):
            continue
        agent_name = agent_doc.get("name")
        if isinstance(agent_name, str) and agent_name:
            names.append(agent_name)
    return names


def shipped_builtin_module_path(app_name: str, module_name: str) -> Path | None:
    """Resolve a ``python -m`` target only when it belongs to ``app_name``'s package."""
    root = shipped_builtin_app_root(app_name)
    if root is None:
        return None
    module_parts = module_name.split(".")
    if not module_parts or not all(part.isidentifier() for part in module_parts):
        return None

    # Reconstruct the dotted module from each ancestor of the immutable app
    # root. This supports both core modules (``kiro_crew.apps.builtins.*``)
    # and edition package namespaces without importing an attacker-selected
    # parent package merely to call ``find_spec``.
    for base in root.parents:
        target = base.joinpath(*module_parts)
        for candidate in (target.with_suffix(".py"), target / "__main__.py"):
            try:
                resolved = candidate.resolve(strict=True)
                if resolved.is_file() and resolved.is_relative_to(root):
                    return resolved
            except (OSError, ValueError):
                continue
    return None


def is_builtin_app(*, app_root: Path | None = None, app_name: str | None = None) -> bool:
    """Return whether immutable package provenance covers the executed path.

    Path-only callers must point inside one of the composed shipped-manifest
    roots. When an app name is available, its shipped manifest must declare
    that exact name and the executable path must resolve inside that app's
    package directory. Mutable ``installed.json`` fields are never provenance.
    """
    if app_root is None:
        return False
    try:
        resolved = app_root.resolve(strict=True)
    except (OSError, ValueError):
        return False
    if app_name is None:
        return any(resolved.is_relative_to(source) for source in _builtin_manifest_sources())
    shipped_root = shipped_builtin_app_root(app_name)
    return shipped_root is not None and resolved.is_relative_to(shipped_root)


def exempt_from_admission(app_name: str, origin: str) -> bool:
    """Whether the admission policy leaves *app_name* out: first-party code that ships here
    unsigned. An install record that says ``builtin`` is not enough, as with
    :func:`is_builtin_app`. Blocking."""
    return origin == "builtin" and shipped_builtin_app_root(app_name) is not None


def _trust_settings() -> dict[str, object]:
    """The ``agent`` execution-grant fields, as raw config values.

    Every execution decision reads them (boot asks once per enabled app), so the
    last read is reused while the config files are unchanged (``config.load_memo``);
    each caller gets its own copies. Raises when the config cannot be loaded.
    """
    # Deferred to avoid importing the full config graph while it imports apps.
    from kiro_crew.config import load_memo
    from kiro_crew.config.loader import KiroCrewConfig

    settings = load_memo.memoized("agent.apps_trust", KiroCrewConfig.load, _trust_settings_of)
    return copy.deepcopy(settings)


def _trust_settings_of(config: Any) -> dict[str, object]:
    agent = config.agent
    return {
        "allow_third_party": getattr(agent, "apps_allow_third_party", False),
        "names": copy.deepcopy(getattr(agent, "apps_trusted", [])),
        "repositories": copy.deepcopy(getattr(agent, "apps_trusted_repositories", {})),
        "local": copy.deepcopy(getattr(agent, "apps_trusted_local", [])),
        # A config file, or its agent section, was there and did not read: the values
        # above are then defaults, not what the owner set.
        "unread": getattr(config, "_base_unreadable", False) is True
        or getattr(config, "_overlay_unreadable", False) is True
        or getattr(config, "_config_layer_unread", False) is True
        or "agent" in (getattr(config, "_read_degraded_sections", None) or ()),
    }


def _trust_unread(app_name: str) -> bool:
    """Whether *app_name*'s missing trust may be a settings file that did not read.

    Also when the trust is there on this second look: the first one failed then.
    """
    try:
        settings = _trust_settings()
        names = settings["names"]
        return (
            settings.get("unread") is True
            or settings["allow_third_party"] is True
            or (isinstance(names, list) and app_name in names)
        )
    except Exception:  # noqa: BLE001 - the settings cannot be loaded
        return True


def third_party_execution_allowed() -> bool:
    """Return the operator's explicit third-party execution decision.

    Absence, malformed values, and config-load failures all deny.  The strict
    identity check intentionally rejects truthy values such as ``1`` or
    ``"true"``; only a validated JSON boolean ``true`` is an admission.
    Environment variables are not consulted, so a child/app-controlled env value
    cannot widen this process-level trust boundary.
    """
    try:
        return _trust_settings()["allow_third_party"] is True
    except Exception as exc:  # noqa: BLE001 - unreadable policy must fail closed
        logger.error(
            "%s: config load failed (%s); refusing third-party app execution",
            _ALLOW_ALL_SETTING_PATH,
            exc,
        )
        return False


def trusted_app_names() -> frozenset[str]:
    """App names the operator granted third-party execution ONE AT A TIME.

    The narrow counterpart to :func:`third_party_execution_allowed`: a name here
    admits exactly that app's code and says nothing about any other app, so a
    user who wants one registry app does not thereby authorise every future one.

    Every failure mode yields the EMPTY set (fail closed): an unreadable config,
    a non-list value, and a non-string member all deny rather than widening.
    Entries are matched literally against the app's manifest name — no globbing,
    no path semantics — and an entry that is not a well-formed app name is
    dropped, so ``"*"``, ``"../x"`` and ``""`` can never admit anything. Trusting
    every app is deliberately NOT expressible here; that is what the explicit
    ``agent.apps_allow_third_party`` boolean is for.
    """
    try:
        raw = _trust_settings()["names"]
    except Exception as exc:  # noqa: BLE001 - unreadable policy must fail closed
        logger.error(
            "%s: config load failed (%s); refusing per-app trust grants",
            _TRUST_SETTING_PATH,
            exc,
        )
        return frozenset()
    if not isinstance(raw, list):
        logger.error("%s: not a JSON array; ignoring every grant", _TRUST_SETTING_PATH)
        return frozenset()
    if len(raw) > _MAX_GRANT_ENTRIES:
        # Bound the per-decision cost of a pathological config rather than
        # denying outright: the operator's real grants are at the front of an
        # append-ordered list, so truncating preserves them while capping work.
        logger.error(
            "%s: %d entries exceeds the %d cap; considering only the first %d",
            _TRUST_SETTING_PATH,
            len(raw),
            _MAX_GRANT_ENTRIES,
            _MAX_GRANT_ENTRIES,
        )
        raw = raw[:_MAX_GRANT_ENTRIES]
    return frozenset(
        entry for entry in raw if isinstance(entry, str) and APP_NAME_RE.fullmatch(entry)
    )


def trusted_app_repository(app_name: str) -> str:
    """Repository recorded when *app_name* received its execution grant.

    An empty result means there is no active repository-bound grant. A legacy
    name grant written before repository binding existed therefore returns
    empty; :func:`repository_bound_grant_denied` decides whether that grant can
    still cover confirmed-local code or needs one-time repository re-consent.
    A repository record without a matching effective entry in
    ``agent.apps_trusted`` is inert, so stale metadata can never block an
    unrelated install after its grant was removed.
    """
    try:
        settings = _trust_settings()
        raw_names = settings["names"]
        raw_repositories = settings["repositories"]
    except Exception as exc:  # noqa: BLE001 - unreadable policy has no usable binding
        logger.error(
            "%s: config load failed (%s); ignoring repository bindings",
            _TRUST_REPOSITORIES_SETTING_PATH,
            exc,
        )
        return ""
    if not isinstance(raw_names, list) or app_name not in raw_names:
        return ""
    if not APP_NAME_RE.fullmatch(app_name) or not isinstance(raw_repositories, dict):
        return ""
    repository = raw_repositories.get(app_name)
    return repository.strip() if isinstance(repository, str) else ""


def trusted_local_app_names() -> frozenset[str]:
    """Explicit local-source grant markers that also hold an active name grant."""
    try:
        settings = _trust_settings()
        raw_names = settings["names"]
        raw_local = settings["local"]
    except Exception as exc:  # noqa: BLE001 - unreadable policy must fail closed
        logger.error(
            "agent.apps_trusted_local: config load failed (%s); ignoring local grants",
            exc,
        )
        return frozenset()
    if not isinstance(raw_names, list) or not isinstance(raw_local, list):
        return frozenset()
    active = {
        name
        for name in raw_names[:_MAX_GRANT_ENTRIES]
        if isinstance(name, str) and APP_NAME_RE.fullmatch(name)
    }
    return frozenset(
        name
        for name in raw_local[:_MAX_GRANT_ENTRIES]
        if isinstance(name, str) and APP_NAME_RE.fullmatch(name) and name in active
    )


def _repository_grant_denied_for_binding(
    app_name: str,
    *,
    binding: str,
    local_binding: bool = False,
    repository: str | None = None,
) -> str | None:
    """Compare one already-active grant without re-reading trust config.

    Kept separate so snapshot construction can classify every bounded grant from
    one config read while sharing the exact runtime provenance decision.
    """
    if not binding:
        # Any non-empty source coordinate is repository-backed. An explicit local
        # marker covers an empty coordinate without consulting mutable installed
        # metadata; that is what prevents an old name-only grant from authorising
        # a fresh same-name local takeover.
        unread = False
        if repository is not None and repository.strip():
            repository_backed = True
        elif repository is not None and local_binding:
            return None
        else:
            repository_backed = True
            unread = True  # until the record reads
            try:
                from kiro_crew.apps.manager import get_app
                from kiro_crew.apps.registry import resolve_installed_trust_repository

                installed = get_app(app_name, grant_rows=False)
                if installed is not None:
                    resolved, installed_repository = resolve_installed_trust_repository(
                        installed, allow_registry_lookup=False
                    )
                    repository_backed = not resolved or bool(installed_repository)
                    unread = False
            except Exception:  # noqa: BLE001 - unknown provenance must fail closed
                # This helper is also called while classifying config-derived
                # grant names for the dashboard snapshot.  Config values are
                # untrusted and may themselves be secrets, while exception
                # messages can reflect repository coordinates.  Keep the
                # diagnostic to a compile-time classification: neither value is
                # needed to make the fail-closed decision below.
                logger.warning("legacy app trust provenance could not be resolved")
                repository_backed = True
        if not repository_backed:
            # Migration compatibility for an old grant over an app that remains
            # installed with positively local provenance. It does not cover a
            # fresh install after that occupant disappears.
            return None
        # No coordinates cross this boundary. Repository URLs may contain
        # userinfo credentials and this reason is returned and audited broadly.
        reason = (
            "local-source execution trust does not cover repository-backed "
            "code; refresh the app listing, review its current repository, "
            "and grant trust again"
            if local_binding
            else "execution trust predates repository binding and is inactive for "
            "repository-backed code; refresh the app listing, review its current "
            "repository, and grant trust again"
        )
        return UnreadDenial(reason) if unread else reason

    actual = repository
    unread = False
    if actual is None:
        try:
            from kiro_crew.apps.manager import get_app
            from kiro_crew.apps.registry import resolve_installed_trust_repository

            installed = get_app(app_name, grant_rows=False)
            if installed is None:
                actual = ""
                unread = True
            else:
                resolved, actual = resolve_installed_trust_repository(
                    installed, allow_registry_lookup=False
                )
                if not resolved:
                    actual = ""
        except Exception:  # noqa: BLE001 - provenance failure must deny execution
            logger.warning("bound app trust provenance could not be resolved")
            actual = ""
            unread = True

    try:
        # Deferred with the resolver above to avoid execution -> registry import
        # recursion during module initialisation.
        from kiro_crew.apps.registry import _has_git_suffix, _same_git_target

        matches = bool(actual) and _same_git_target(binding, actual)
        if (
            matches
            and repository is not None
            and _has_git_suffix(binding) != _has_git_suffix(actual)
        ):
            # A clone target about to be used must carry the spelling the grant
            # recorded. The one exception is the installed app's own recorded
            # source: the update pin already holds it to that exact URL, so a
            # grant stored without the suffix keeps covering its updates.
            matches = _is_installed_source(app_name, actual)
    except Exception:  # noqa: BLE001 - comparison failure must not widen trust
        logger.warning("app trust repository comparison failed")
        matches = False
    if matches:
        return None
    # Do not echo either coordinate. Clone URLs may contain userinfo or other
    # credentials, and this denial is returned through APIs and logged by every
    # execution caller. The comparison above needs the exact values; the error
    # surface only needs the decision and remediation.
    reason = (
        "execution trust does not match the current code source; revoke the grant "
        "and review this source before granting it again"
    )
    return UnreadDenial(reason) if unread else reason


def _is_installed_source(app_name: str, repository: str) -> bool:
    """Whether *repository* is, as text apart from credentials, *app_name*'s install URL."""
    from kiro_crew.apps.manager import get_app
    from kiro_crew.apps.registry import _same_git_url_text

    installed = get_app(app_name, grant_rows=False)
    source_url = installed.get("sourceUrl") if installed is not None else None
    return isinstance(source_url, str) and _same_git_url_text(source_url, repository)


def repository_bound_grant_denied(app_name: str, *, repository: str | None = None) -> str | None:
    """Return why *app_name*'s repository-bound grant does not cover this code.

    ``repository`` is the clone target a source-changing caller is about to use.
    Runtime callers omit it; the installed record is then resolved independently.
    A grant without a repository entry is the historical name-only form.  It
    remains sufficient only for code the caller positively identifies as local.
    Repository-backed code (and runtime provenance that cannot be resolved) must
    receive one fresh consent so the repository coordinate is recorded.

    Imports are deferred because ``apps.registry`` imports this module.  Any
    failure to resolve a bound grant denies: treating an unreadable provenance as
    a legacy name-only grant would turn a metadata failure into code execution.
    """
    # Manager install/update/register call this helper even for untrusted apps;
    # an inert/stale binding must not become an independent denial surface.
    if app_name not in trusted_app_names():
        return None
    return _repository_grant_denied_for_binding(
        app_name,
        binding=trusted_app_repository(app_name),
        local_binding=app_name in trusted_local_app_names(),
        repository=repository,
    )


def _execution_admission(
    app_name: str,
    *,
    app_root: Path | None = None,
    repository: str | None = None,
) -> tuple[str | None, str]:
    """Decide execution admission for *app_name*, and nothing else.

    Returns ``(denial_reason, provenance)``; a reason of ``None`` is an
    admission. Writes no SEL audit row — that is the whole difference from
    :func:`app_execution_denied`. It is not silent: the provenance helpers it
    calls warn when a trust record cannot be read.

    Split out so its two callers cannot drift apart.
    :func:`app_execution_denied` is this plus the SEL admission row, and is what
    every surface about to run code must use. :func:`third_party_ceiling_closed`
    is this WITHOUT the row, for a poller that re-asks the same question about an
    already-running backend every few seconds. Restating the decision in the
    poller instead would let the two answers diverge, and on this boundary a
    divergence means a backend still executing under a ceiling the operator
    believes is closed — the exact failure the ceiling exists to prevent.
    """
    builtin = is_builtin_app(app_name=app_name, app_root=app_root)
    name_granted = not builtin and app_name in trusted_app_names()
    repository_denied = (
        repository_bound_grant_denied(app_name, repository=repository) if name_granted else None
    )
    granted = name_granted and repository_denied is None
    if builtin:
        provenance = "provenance=shipped_builtin"
    elif granted:
        provenance = "provenance=trusted_grant"
    elif name_granted:
        provenance = "provenance=trusted_grant_repository_mismatch"
    else:
        provenance = "provenance=unverified"
    if builtin or granted or third_party_execution_allowed():
        # Imported here: an MCP helper loads this module and never reaches the latch.
        from kiro_crew.apps import boot_latch

        if builtin or boot_latch.admit(app_name):
            return None, provenance
        # Unread: whoever takes its resources down keeps the owner's edits.
        return UnreadDenial("this app is being restored; it starts when that is done"), provenance

    reason = repository_denied or (
        # Settings -> Security -> Third-party apps only lists and revokes per-app
        # grants; the grant itself is made by the App Store's install, update or
        # enable prompt.
        "third-party app execution is disabled; trust this app alone from the "
        "dashboard's App Store, whose install, update and enable prompts ask for it "
        f"({_TRUST_SETTING_PATH}), or set {_ALLOW_ALL_SETTING_PATH}=true to allow "
        "every third-party app's Python, backend, and manifest shell code"
    )
    if repository_denied is None and _trust_unread(app_name):
        reason = UnreadDenial(reason)
    return reason, provenance


def app_execution_denied(
    app_name: str,
    *,
    action: str,
    app_root: Path | None = None,
    caller: str = "gateway",
    repository: str | None = None,
    admitted: dict[str, int] | None = None,
) -> str | None:
    """Return a denial reason when an app execution surface must not run.

    Shipped package code is exempt only when ``app_root`` resolves inside the
    immutable builtin package registered for ``app_name``.  Every other target
    requires EITHER a per-app grant in ``agent.apps_trusted`` (the narrow form,
    admitting this app alone) OR ``agent.apps_allow_third_party`` set to the JSON
    boolean ``true`` (the blanket form). A repository-bound name grant must also
    match either the caller-supplied source coordinate (before install/update) or
    the independently resolved installed provenance (at runtime). Allowed and
    denied decisions are audited best-effort, but audit unavailability never
    changes the execution decision.

    The decision itself lives in :func:`_execution_admission`; this is that
    decision plus its audit row. Use THIS at every surface that is about to run
    code, so the admission or the refusal is recorded.

    *admitted* is for one pass over every installed app: an admission is counted in it,
    by provenance, and :func:`audit_admitted_apps` records them all in one row when the
    pass is over. A refusal is always a row of its own.
    """
    reason, provenance = _execution_admission(app_name, app_root=app_root, repository=repository)
    if reason is None:
        if admitted is not None:
            admitted[provenance] = admitted.get(provenance, 0) + 1
            return None
        try:
            sel().log_api_access(
                caller=caller,
                operation="app_execution_admission",
                outcome="allowed",
                resources=f"action={action!r} {provenance}",
            )
        except Exception:  # noqa: BLE001 - admission must survive audit unavailability
            logger.debug("app execution admission audit failed", exc_info=True)
        return None

    try:
        sel().log_api_access(
            caller=caller,
            operation="app_execution_admission",
            outcome="denied",
            resources=f"action={action!r} {provenance}",
            error=reason,
        )
    except Exception:  # noqa: BLE001 - denial must survive audit unavailability
        logger.debug("app execution denial audit failed", exc_info=True)
    return reason


def audit_admitted_apps(admitted: dict[str, int], *, action: str, caller: str = "gateway") -> None:
    """Record the admissions :func:`app_execution_denied` counted, a row per provenance.

    How many, never which: no row of this decision names an app.
    """
    for provenance, apps in admitted.items():
        try:
            sel().log_api_access(
                caller=caller,
                operation="app_execution_admission",
                outcome="allowed",
                resources=f"action={action!r} {provenance} apps={apps}",
            )
        except Exception:  # noqa: BLE001 - admission must survive audit unavailability
            logger.debug("app execution admission audit failed", exc_info=True)


def third_party_ceiling_closed(app_name: str) -> str | None:
    """Denial reason when an ALREADY-RUNNING app is not admitted to execute.

    The same decision as :func:`app_execution_denied`, read from the same
    :func:`_execution_admission` core, and deliberately WITHOUT its audit row.

    Takes a NAME ONLY, and deliberately offers no ``app_root``.
    :func:`_execution_admission` accepts one and resolves it through
    :func:`is_builtin_app`; that is right at an admission, where the gate holds
    the path it is about to execute and vets it once, before the code runs. It is
    wrong here. A path resolved at RE-CHECK time is read from a filesystem the
    app can write, so a symlink planted after admission would win the
    shipped-code exemption from the very sweep that exists to stop it. The
    re-check resolves nothing: it reads ``AppProcess.admitted_builtin``, the
    boolean this gate already decided on the vetted path. A parameter here would
    be the door back into that, so there is none to pass.

    The caller is a poller, not an admission point: the per-backend liveness
    watch re-asks this about every live third-party backend every
    ``_HEALTH_WATCH_INTERVAL`` seconds. An ``allowed`` row per app per sweep
    would add thousands of rows a day whose whole content is "nothing changed",
    burying the admissions the audit trail exists to show — the ones taken at a
    module load, a backend spawn, or an enable. Nothing is being authorised here;
    something already running is being re-examined.

    A DENIAL from here is never silent. A caller that acts on the reason audits
    through :func:`app_execution_denied` at the point it acts, so a revocation
    writes exactly the row the gate writes. Only the unchanged answer goes
    unrecorded.
    """
    reason, _provenance = _execution_admission(app_name)
    if reason is None:
        return None
    # An UNRESOLVABLE provenance is a DENIAL here, exactly as it is at the gate.
    #
    # It is tempting to spare a legitimately trusted backend a transient
    # ``installed.json`` read fault by returning no verdict when the record behind a
    # name grant cannot be read. That suppression is reachable BY THE APP: the file
    # lives in the app's own writable tree, so deleting it -- or chmod'ing it, or
    # holding it locked -- makes its own provenance unresolvable on demand and buys its
    # backend an indefinite reprieve from the sweep that exists to stop it. It is the
    # evasion the POPULATION rule in ``_revoke_if_ceiling_closed`` already refuses,
    # arriving by a different door.
    #
    # No signal derived from that file separates the fault from the forgery, because the
    # app owns the file. So none is used. What can still spare a running backend here is
    # what the app cannot write: the operator's config, and the builtin classification
    # the gateway captured on the execution target it vetted at admission.
    return reason
