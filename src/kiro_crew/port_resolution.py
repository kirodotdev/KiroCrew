"""Client-side gateway port resolution — a deliberately light leaf module.

Home of the resolution chain every *client* of a running gateway uses to find
the port it should talk to: the CLI client commands (``token`` / ``status`` /
``logout`` / ``stop``) and the MCP stdio server's gateway callbacks. Both kinds
of consumer import this module at module scope; :mod:`kiro_crew.cli_server`
re-exports every name so its public surface (and the many tests that patch
these symbols there) is unchanged.

Leanness is this module's contract, not an accident: the MCP stdio server is
spawned once per CLI session and must not pay for ``cli_server``'s import graph
(frontend build, service controllers, preflight, embeddings) just to learn a
port number. Every import below is either stdlib or a module the MCP server
already loads at startup. A regression test asserts that importing this module
does not pull in ``kiro_crew.cli_server``.

Patch-namespace contract
------------------------

A large body of tests patches these symbols in the ``cli_server`` namespace
(``kiro_crew.cli_server._gateway_owns_port`` and friends). Chain-internal
calls therefore resolve their callee through :func:`_patchable`, which
prefers the ``cli_server`` namespace whenever that module is loaded and falls
back to this module otherwise. In production the two namespaces hold the very
same function objects (``cli_server`` re-exports them), so the lookup is
behaviour-neutral; under test it is what lets a patch in the ``cli_server``
namespace intercept a call made from inside the chain. The flip side: patch
``cli_server.<name>``, not this module's namespace — patching a name here
does NOT intercept chain-internal calls while ``cli_server`` is loaded, and
in a test process it almost always is.
"""

from __future__ import annotations

import functools
import logging
import os
import re
import shlex
import subprocess
import sys
import urllib.parse
from typing import Any

from kiro_crew import platform_compat

# Referenced only through _patchable's ``globals()`` fallback (the class NAME
# is itself a patch target — see _config_url_port), which flake8 cannot see.
from kiro_crew.config.loader import KiroCrewConfig  # noqa: F401
from kiro_crew.config.loader import _DEFAULT_PORT
from kiro_crew.dashboard.origin import parse_dashboard_url
from kiro_crew.instances import run_marker

#: Module whose namespace test patches of the chain target.
#: Looked up lazily via ``sys.modules`` — importing it here would recreate the
#: exact heavy import edge this module exists to remove.
_PATCH_NS = "kiro_crew.cli_server"


def _patchable(name: str) -> Any:
    """Resolve chain-internal callee *name* through the patched namespace.

    Returns the attribute from :data:`_PATCH_NS` when that module is loaded
    (so ``mock.patch("kiro_crew.cli_server.<name>")`` intercepts calls made
    from inside the chain, exactly as it did when the chain lived there), and
    from this module's own globals otherwise (the MCP stdio server never loads
    ``cli_server``). The ``getattr`` fallback also covers the window where
    ``cli_server`` is mid-import and has not bound its re-exports yet.
    """
    mod = sys.modules.get(_PATCH_NS)
    if mod is not None:
        fn = getattr(mod, name, None)
        if fn is not None:
            return fn
    return globals()[name]


def _config_url_port() -> int | None:
    """Port explicitly named by ``dashboard.url``, or ``None``.

    Distinct from :func:`parse_dashboard_url`, which substitutes
    ``_DEFAULT_PORT`` for a portless URL (``http://my.host``). That substitution
    is right for the *server* (it must bind something) but wrong for a client:
    it would report "config says 5476" and short-circuit the run-marker
    fallback below, even though the user never named a port. So detect the
    explicit case and let a portless URL fall through.
    """
    try:
        # The class NAME resolves through the patched namespace, not just the
        # chain functions: tests rebind ``cli_server.KiroCrewConfig`` wholesale
        # (``patch("kiro_crew.cli_server.KiroCrewConfig")``), which a direct
        # global read here would silently miss.
        cfg = _patchable("KiroCrewConfig").load()
        url = cfg.dashboard.url or ""
    except Exception:
        # Config load failures must not break client commands.
        return None
    if not isinstance(url, str):
        # ``dashboard.url`` is user-editable JSON and core installs may lack
        # jsonschema, so the value can be any type (``"url": 123``). urlparse
        # raises TypeError on a non-str, which is NOT a ValueError — without
        # this guard a bad config type would crash every client command.
        logging.getLogger(__name__).warning(
            "Ignoring non-string dashboard.url of type %s", type(url).__name__
        )
        return None
    if not url:
        return None
    try:
        _, port = parse_dashboard_url(url)
        # parse_dashboard_url already normalises the scheme, tolerates malformed
        # URLs and applies the KIROCREW_PORT override; re-split only to learn
        # whether the port was written down or defaulted in.
        explicit = urllib.parse.urlsplit(url if "://" in url else f"http://{url}").port
    except (TypeError, ValueError):
        return None
    return port if explicit is not None else None


def _gateway_owns_port(port: int) -> bool:
    """True only when *this user's* gateway process is listening on *port*.

    Reachability is not enough to trust a discovered port. Client commands hand
    the local secret to whatever answers (``_token`` and ``_logout`` send
    ``X-Local-Secret``), and ``clear_marker`` runs only on graceful shutdown —
    so a crashed gateway leaves a marker naming a port some unrelated process
    may since have bound. A bare TCP connect would walk the secret straight into
    that process, which could then mint owner tokens against the real gateway.

    A command-line check is not enough either: argv is attacker-chosen, so a
    listener launched as ``/tmp/kirocrew gateway`` would pass it. The proof used
    here is an identity the attacker cannot forge, in three parts:

    1. **Recorded pid** — ``run_marker.read_pid(port)`` reads the sidecar the
       gateway wrote at ``0600`` inside the ``0700`` ``run/`` dir. Another local
       user cannot write it, so they cannot nominate a process of theirs.
    2. **Holds the port** — that pid must itself hold a LISTEN socket on the
       port, on any address
       (``platform_compat.process_owns_port_listener``). This is what makes a stale
       recorded pid harmless: it has to actually hold the port we are about to
       send the secret to.
    3. **Owned by us, and ours** — the pid's uid must equal the caller's
       (``process_owner_uid``), and its argv must look like a gateway. The uid
       check is what closes pid *recycling* into a foreign user's process; argv
       remains only as defense in depth, never as the sole proof.

    A same-user attacker is out of scope by construction: they can already read
    ``.local_secret`` (mode ``0600``, their own uid), so nothing here can be an
    escalation for them. The boundary this closes is a *different* local user.

    **Fails closed** at every step: no sidecar, no recorded pid, a pid that does
    not hold the port, an unresolvable uid, an unreadable socket table or
    descriptor list, a missing or incomplete lookup tool, or a throwing one —
    all deny, and discovery is skipped in favour of the documented default.
    ``--port`` and ``KIROCREW_PORT`` remain available on such hosts.

    **Non-POSIX denies outright.** ``process_owner_uid`` cannot report an owner
    on Windows, and a home that is writable by another user (a shared or
    misconfigured ``KIROCREW_HOME``) would let them replace both the marker and
    the sidecar with a forged listener — the file-permission argument that
    carries step 1 is exactly what stops holding there. Rather than trust
    steps 1-2 alone, discovery is skipped: Windows users keep ``--port`` /
    ``KIROCREW_PORT``, which is precisely where they were before this fallback
    existed, so nothing regresses. This is the one place the feature is
    deliberately unavailable rather than approximated.
    """
    if not platform_compat.IS_POSIX:
        return False
    recorded = run_marker.read_pid(port)
    if recorded is None:
        return False
    # Asked of the recorded pid alone, rather than listing every pid on the port
    # with a system-wide lsof pass. That pass costs 115-275 ms on a busy host, and
    # a pooled control-plane backend re-proves ownership on every call that posts
    # back to the gateway. Any LISTEN socket on the port counts, whatever address
    # it is bound to: boot's marker prune and sibling-port check read this as
    # "that gateway is alive", and a gateway bound to one interface or to ::1
    # alone has no loopback-covering socket. Anything but a completed True denies.
    try:
        if platform_compat.process_owns_port_listener(recorded, port) is not True:
            return False
    except Exception:
        return False
    owner = platform_compat.process_owner_uid(recorded)
    if owner is None or owner != os.getuid():
        return False
    # The argv check stays: no authenticated proof is available at this point.
    # This check gates sending the local secret, and the only other proofs
    # are a pid file and a uid. A gateway with an unknown spawn shape falls
    # back to --port instead.
    return _patchable("_is_kirocrew_process")(recorded)


def port_is_gateway_owned(port: int) -> bool:
    """The chain's ownership proof, for a credential-bearing caller outside it.

    :func:`_gateway_owns_port` is step 5's own guard, and step 5 is the only
    step that has one. A caller whose port arrived through a step carrying NO
    ownership evidence — an inherited ``KIROCREW_BOUND_PORT``, an operator
    ``KIROCREW_PORT``, a configured ``dashboard.url`` — and which is about to
    attach the internal secret to a request needs that same proof on its own
    account. Exposing it here keeps such a caller from reaching for a private
    name, and routing through :func:`_patchable` keeps a test that patches
    ``cli_server._gateway_owns_port`` intercepting as it always has.

    Inherits the underlying proof's contract unchanged: fails closed on every
    missing or unverifiable step, and denies outright on non-POSIX, where the
    file-permission argument the proof rests on does not hold.
    """
    return bool(_patchable("_gateway_owns_port")(port))


def _marker_port() -> int | None:
    """Port of the sole gateway-owned run-marker, or ``None``.

    Zero-configuration discovery for the common single-gateway box: the gateway
    already advertises itself by writing ``<data-home>/run/gateway-<port>.bin``
    (see :mod:`kiro_crew.instances.run_marker`), so a client with no ``--port``,
    no ``KIROCREW_PORT`` and no port in ``dashboard.url`` can read that instead
    of assuming 5476 and connecting to a dead port.

    Two guards keep this from being a guess:

    * **Ownership.** Only ports where a verified Kiro Crew gateway process is
      listening count (:func:`_gateway_owns_port`); a stale marker, or one whose
      port has been taken over by an unrelated process, is discarded.
    * **Ambiguity.** With several gateways up there is no basis to pick one, so
      this refuses (returns ``None``, landing on the documented default) and
      tells the user on stderr which ports it saw and how to name one.
    """
    try:
        candidates = run_marker.marker_ports()
    except Exception:
        return None
    if not candidates:
        return None
    owns = _patchable("_gateway_owns_port")
    owned = [p for p in candidates if owns(p)]
    if len(owned) == 1:
        return owned[0]
    if len(owned) > 1:
        print(
            f"Warning: Multiple gateways are running (ports {', '.join(str(p) for p in owned)}); "
            f"not guessing which one you meant — using {_DEFAULT_PORT}. "
            "Pass --port or set KIROCREW_PORT to target a specific gateway.",
            file=sys.stderr,
        )
    return None


def resolve_client_port(cli_port: int | None) -> int:
    """Return the dashboard port a *client* CLI command (token/status/logout/stop)
    should talk to.

    Resolution order:

    1. Explicit ``--port`` CLI flag if the user passed one (``cli_port`` is not ``None``).
    2. ``KIROCREW_PORT`` env var if set to a valid integer. Deliberately ABOVE
       the bound-port export: an explicitly-set ``KIROCREW_PORT`` is how a
       caller retargets a child at a DIFFERENT gateway — ``pod exec`` builds a
       client env with ``KIROCREW_PORT=<pod-port>`` precisely so the command
       reaches the pod, while the inherited ``KIROCREW_BOUND_PORT`` still
       names the spawning LIVE gateway. Ranking the bound value higher would
       walk pod ``token``/``status``/``logout`` (and the local secret they
       carry) into the live gateway — a cross-plane isolation break.
    3. ``KIROCREW_BOUND_PORT`` env var if set to a valid integer — the port the
       parent gateway ACTUALLY owns: on the dashboard path it is exported the
       moment the port is reserved (bound and listening, not yet accepting — see
       ``dashboard.server._reserve_dashboard_port``), and
       ``dashboard.server._export_bound_port`` republishes it once serving
       starts. Below the operator override
       (see above); above config because a bound fact from the live parent
       beats a guess re-derived from a portless ``dashboard.url``.
    4. Port explicitly named by ``dashboard.url`` in the config file
       (``<data-home>/config.json``), when it parses.
    5. The sole gateway-owned run-marker (``<data-home>/run/gateway-<port>.bin``)
       — see :func:`_marker_port`. Skipped when no marker's port is held by a
       verified gateway process, and refused (with a stderr hint) when several
       are.
    6. ``_DEFAULT_PORT`` (5476) as the final fallback.

    Steps 1, 2 and 4 match the server-side ``parse_dashboard_url()`` logic so
    that ``kirocrew token`` / ``status`` / ``logout`` / ``stop`` all hit the
    same port the gateway is actually bound to when the user has configured a
    non-default ``dashboard.url`` (for example a dev instance on 6777 or an
    alternative prod port like 7778). Steps 3 and 5 cover the case where
    nothing was configured at all but a gateway is up on a non-default port
    (e.g. started with ``kirocrew gateway --port 6776``): the parent's own
    export, or the running gateway's marker, is better evidence than the 5476
    default.
    """
    port, _ = _patchable("resolve_client_port_ex")(cli_port)
    return port


def resolve_client_port_ex(cli_port: int | None) -> tuple[int, bool]:
    """Like :func:`resolve_client_port`, also reporting HOW the port resolved.

    The second element is ``True`` when the port came from positive evidence
    (an explicit flag, an env var, a configured port, or a verified
    run-marker) and ``False`` when resolution fell through to
    ``_DEFAULT_PORT``. Callers that cache a resolution for the process
    lifetime need the distinction: a fall-through only proves nothing was
    discoverable *at that instant* — during gateway boot the run-marker may
    not be written yet — so pinning it would freeze the weakest outcome
    forever, while every positive source is stable for the process lifetime.
    """
    port, source = _patchable("resolve_client_port_src")(cli_port)
    return port, source != "default"


def resolve_client_port_src(cli_port: int | None) -> tuple[int, str]:
    """Like :func:`resolve_client_port`, also reporting WHERE the port came from.

    The second element names the chain step that produced the port: ``"cli"``,
    ``"env"`` (``KIROCREW_PORT``), ``"bound"`` (``KIROCREW_BOUND_PORT``),
    ``"config"`` (a port explicitly written in ``dashboard.url``), ``"marker"``
    (the sole gateway-owned run-marker), or ``"default"`` (the fall-through).

    The distinction :func:`resolve_client_port_ex` cannot make — and the reason
    this exists — is ``"marker"`` versus the other positive sources. A flag, an
    env var, or a configured port is a *user decision*, stable for the process
    lifetime and safe to cache. A marker-discovered port is only *verified at
    that instant*: the ownership proof says this user's gateway holds the port
    NOW, not that it always will. A gateway that exits or moves frees the port
    for any local process to rebind, so a caller about to attach a credential
    to a request must re-run this chain (re-verifying ownership) rather than
    trust a cached marker resolution.
    """
    if cli_port is not None:
        return cli_port, "cli"
    env_port = os.environ.get("KIROCREW_PORT")
    if env_port:
        try:
            return int(env_port), "env"
        except ValueError:
            # Fall through to bound/config/marker/default — main() validates
            # this early, but guard here too in case the helper is reached via
            # another path.
            pass
    bound_port = os.environ.get("KIROCREW_BOUND_PORT")
    if bound_port:
        try:
            return int(bound_port), "bound"
        except ValueError:
            pass
    cfg_port = _patchable("_config_url_port")()
    if cfg_port:
        return cfg_port, "config"
    discovered = _patchable("_marker_port")()
    if discovered:
        return discovered, "marker"
    return _DEFAULT_PORT, "default"


def resolve_serving_port() -> int:
    """The port THIS gateway process is serving, for its own in-process callers.

    Distinct from :func:`resolve_client_port_ex` in ONE way that matters:
    ``KIROCREW_BOUND_PORT`` is consulted BEFORE ``KIROCREW_PORT``. The client
    resolver reads ``KIROCREW_PORT`` first, which is correct for a CLI client --
    there the variable means "talk to that instance". This resolver is for code
    running INSIDE the gateway (the frame relay, cron dial-port minting, the cron
    trigger endpoint): there the port the process actually bound is ground truth,
    and ``KIROCREW_PORT`` is a request that may be stale or merely inherited. A
    shell that exported ``KIROCREW_PORT=5476`` and then started a second gateway
    with ``--port auto`` leaves both set; the client order would pick 5476, a
    SIBLING, and an in-gateway caller pairing a credential with that port
    authenticates against the wrong instance.

    Reordering the client resolver instead would fix these callers by breaking
    every CLI client's ability to aim at a chosen instance, so the two resolvers
    stay separate. After the bound port, the remaining precedence (``KIROCREW_PORT``
    -> configured -> marker -> default) is shared with the client resolver, so a
    gateway with no bound port exported still honours a dev instance's
    ``KIROCREW_PORT``.

    Returns the port only. Every in-gateway caller reads a per-port credential for
    the returned value, and an unresolved credential reads empty and is refused by
    the strict ingress (fail-closed), so no separate evidence flag is needed.
    """
    bound_port = os.environ.get("KIROCREW_BOUND_PORT")
    if bound_port:
        try:
            return int(bound_port)
        except ValueError:
            pass  # malformed value is no evidence; fall through to the client order
    port, _evidence_backed = resolve_client_port_ex(None)
    return port


def _well_formed_port(value: str) -> bool:
    """1-5 ASCII decimal digits naming a port in 1..65535 (the KAS projection's gate)."""
    return 1 <= len(value) <= 5 and value.isascii() and value.isdecimal() and 0 < int(value) < 65536


def drop_foreign_inherited_port(env: dict[str, str]) -> None:
    """Remove an inherited ``KIROCREW_PORT`` that names a gateway other than this one.

    A gateway started from a shell that already exports ``KIROCREW_PORT`` (an
    agent shell of ANOTHER gateway carries one) keeps that value in its own
    environment beside the ``KIROCREW_BOUND_PORT`` its listener exports
    (``dashboard.server_runtime.listener._export_bound_port``). Every child it
    spawns inherits both, and :func:`resolve_client_port_src` reads
    ``KIROCREW_PORT`` first. The child then dials the OTHER gateway with THIS
    gateway's credential and every tool call fails ``internal_auth_mismatch``.

    Dropping the foreign value, rather than overwriting it with the bound port,
    is deliberate: the listener keeps the two variables apart so the transient
    bound port is never written under the operator-intent name (which
    ``service_environment()`` would bake into a unit file), and nothing here is
    persisted -- it shapes one child's environment at spawn time. With the
    foreign value gone the child's chain falls to ``KIROCREW_BOUND_PORT``, the
    gateway that spawned it.

    A no-op when no well-formed bound port is in *env* (nothing to prove the
    inherited value foreign) or when the inherited value already equals it (the
    operator's own ``KIROCREW_PORT`` that this gateway bound). Mutates *env*.

    Lives here, beside the chain it corrects, because two spawn paths need it:
    the ACP launcher, and the MCP gateway daemon for its pooled control-plane
    backends (``daemon.launch.bind_control_plane_to_owner``), which must not
    import the ACP launcher to get it.
    """
    bound = env.get("KIROCREW_BOUND_PORT", "")
    if not _well_formed_port(bound):
        return
    inherited = env.get("KIROCREW_PORT")
    if inherited is None:
        return
    value = inherited.strip()
    if value.isascii() and value.isdecimal() and int(value) == int(bound):
        return
    env.pop("KIROCREW_PORT", None)


# Subcommands that launch a long-running Kiro Crew *server* process which
# ``kirocrew stop`` may need to terminate. These mirror the entry-point
# subcommands dispatched in ``cli.py`` (``gateway`` / ``dashboard``; ``start``
# is the historical alias). The task runner (``run``) is intentionally excluded:
# it is not bound to the dashboard port, so we must never SIGTERM it from
# ``kirocrew stop``.
_KIROCREW_SERVER_SUBCOMMANDS = frozenset({"gateway", "dashboard", "start"})


def _basename_stem(tok: str) -> str:
    """Basename of *tok* without a Windows ``.exe`` suffix.

    Lets the venv launchers ``python.exe`` / ``kirocrew.exe`` match the same
    checks as their POSIX ``python`` / ``kirocrew`` counterparts. ``shlex.split``
    with ``posix=False`` leaves quotes on some tokens, so strip them too.

    Split on BOTH separators explicitly rather than via ``os.path.basename``:
    that is host-dependent (``posixpath`` on Linux does NOT split backslashes),
    so a Windows cmdline classified on the Linux CI fleet would keep its full
    ``D:\\...\\kirocrew.exe`` path and never match. This is host-independent — a
    basename is whatever follows the last ``/`` or ``\\``.

    Module scope rather than nested in :func:`_args_look_like_kirocrew` so
    :func:`kiro_crew.cli_server._own_console_script` shares the one definition.
    """
    cleaned = tok.strip('"')
    base = cleaned.replace("\\", "/").rsplit("/", 1)[-1]
    if base.lower().endswith(".exe"):
        base = base[:-4]
    return base


@functools.lru_cache(maxsize=1)
def _gateway_module_roots() -> frozenset[str]:
    """Top-level module names a Kiro Crew gateway can be booted from with ``-m``.

    Always ``kiro_crew``. A **composed edition** additionally boots from its
    companion's own module: the companion registers a ``kirocrew.plugins`` entry
    point, and its launcher execs ``-m <that module>`` so the composition root is
    entered instead of the core CLI (execing ``-m kiro_crew`` skips the
    companion's own ``cli.main``). Hardcoding ``kiro_crew`` therefore made
    :func:`_args_look_like_kirocrew` reject the gateway of every composed
    install, so ``kirocrew stop`` / ``restart`` filtered out the one listening
    pid and reported "No Kiro Crew gateway currently running on port <p>".

    Derived from the installed entry points rather than a hardcoded list of
    edition names: core must not know any companion's module name, and a new
    edition must not have to be added here.

    ``plugin_entry_points`` is imported lazily — this module's leanness contract
    (see the module docstring) forbids pulling the platform package at import
    time, and only the ``stop`` / ``restart`` path needs this answer. Cached
    because the caller asks once per candidate pid, and the entry-point set
    cannot change inside one CLI process.
    """
    roots = {"kiro_crew"}
    try:
        from kiro_crew.platform.discovery import plugin_entry_points

        for ep in plugin_entry_points():
            # "kirocrew_amazon.compose:build_x" -> "kirocrew_amazon". Parsed from
            # ``value`` rather than ``ep.module`` so a malformed entry cannot
            # raise here: this only ever widens a best-effort match.
            root = str(getattr(ep, "value", "")).split(":", 1)[0].split(".", 1)[0].strip()
            if root:
                roots.add(root)
    except Exception:  # noqa: BLE001 -- a best-effort widening, never a hard gate
        logging.getLogger(__name__).debug("composed gateway module discovery failed", exc_info=True)
    return frozenset(roots)


def _args_look_like_kirocrew(args: str) -> bool:
    """Return ``True`` if a process command-line *args* string is a Kiro Crew server.

    This gates ``os.kill(pid, SIGTERM)`` in ``cli_server._stop``, so it must be
    **precise** (never match an unrelated process that merely mentions
    "kirocrew") while still recognising *every* way the gateway can be spawned.

    Instead of enumerating brittle substring variants (``kiro_crew.gateway`` vs
    ``kiro_crew gateway`` vs ``kirocrew gateway`` …), we parse the command line
    *structurally* and key on the real module/binary name plus a known server
    subcommand (:data:`_KIROCREW_SERVER_SUBCOMMANDS`). This is deterministic and
    robust to interpreter path, Python version suffix, and whitespace. Two spawn
    shapes are recognised, and only as the program being run: argv[0], or what a
    Python argv[0] runs after its own options. The same words later in another
    program's arguments (``ssh -L ... host kirocrew gateway``) never match:

    * **Module invocation** — ``<python> -m kiro_crew <subcmd>`` (the form used by
      a service install and the launchd/systemd service), plus the legacy dotted
      form ``<python> -m kiro_crew.<subcmd>``. The interpreter must be argv[0]
      with only its own options before ``-m``, so we don't misread some other
      tool's ``-m`` flag (e.g. ``grep -m``) or a ``-c`` program's arguments.
      A composed edition's own module counts too — see
      :func:`_gateway_module_roots`.
    * **Console script** — ``/path/to/kirocrew <subcmd>`` (used when the
      ``kirocrew`` wrapper resolves on ``PATH``), run directly or as the script
      a Python interpreter runs (a shebang, or a Windows venv's ``kirocrew.exe``).

    Examples::

        >>> _args_look_like_kirocrew("/x/python3.10 -m kiro_crew gateway")
        True
        >>> _args_look_like_kirocrew("python3 -m kiro_crew.dashboard")
        True
        >>> _args_look_like_kirocrew("/usr/local/bin/kirocrew start")
        True
        >>> _args_look_like_kirocrew("python -m kiro_crew run /tmp/spec.md")  # task runner
        False
        >>> _args_look_like_kirocrew("vim /tmp/kirocrew-notes.txt")
        False
        >>> _args_look_like_kirocrew("ssh -L 5476:127.0.0.1:5476 host kirocrew gateway")
        False
    """
    # ``ps -o args=`` (POSIX) returns a shell-style string; tokenize it the way
    # the shell would, falling back to a naive split on a malformed string (an
    # odd quote) so this best-effort check never raises. Win32_Process.CommandLine
    # (Windows WMI) is split by the C runtime's own rules instead.
    if platform_compat.IS_WINDOWS:
        # The C runtime separates on space and tab only; a read that ends in a
        # newline (``ps``-style output) must not glue it to the last argument.
        return _argv_look_like_kirocrew(_windows_argv(args.strip()))
    try:
        tokens = shlex.split(args)
    except ValueError:
        tokens = args.split()
    return _argv_look_like_kirocrew(tokens)


def _windows_argv(command_line: str) -> list[str]:
    """*command_line* split the way the Microsoft C runtime builds ``argv``.

    Spaces and tabs outside quotes separate arguments, and ``"`` toggles quoting
    (an apostrophe is an ordinary character). A run of backslashes is literal
    unless a ``"`` follows it: 2n backslashes then give n and the quote toggles,
    2n+1 give n and a literal ``"``. Inside quotes ``""`` is a literal ``"``.
    So ``"C:\\Program Files\\Python\\python.exe" "-Wignore:x y" -m kiro_crew``
    gives the interpreter path, the one ``-W`` option and the module unquoted.
    """
    args: list[str] = []
    current: list[str] = []
    in_arg = in_quotes = False
    index, length = 0, len(command_line)
    while index < length:
        char = command_line[index]
        if char in " \t" and not in_quotes:
            if in_arg:
                args.append("".join(current))
                current, in_arg = [], False
            index += 1
            continue
        in_arg = True
        if char == "\\":
            run = index
            while index < length and command_line[index] == "\\":
                index += 1
            count = index - run
            if index < length and command_line[index] == '"':
                current.append("\\" * (count // 2))
                if count % 2:
                    current.append('"')
                    index += 1
            else:
                current.append("\\" * count)
            continue
        if char == '"':
            if in_quotes and index + 1 < length and command_line[index + 1] == '"':
                current.append('"')
                index += 2
                continue
            in_quotes = not in_quotes
            index += 1
            continue
        current.append(char)
        index += 1
    if in_arg:
        args.append("".join(current))
    return args


def _argv_look_like_kirocrew(tokens: list[str]) -> bool:
    """:func:`_args_look_like_kirocrew` on a process's argument list.

    Only the program being run names the process: argv[0], or the module or
    script a Python argv[0] runs. A later argument never does, so
    ``ssh -L 5476:... host kirocrew gateway`` is not a gateway. Each element is
    one argument, so a path with a space must arrive whole: a command-line
    string that lost the boundaries reads as not a gateway, a missed match and
    never a signal to another process.
    """
    if not tokens:
        return False
    # A relocatable runtime's shim may exec the interpreter through the dynamic
    # loader (``/lib/ld-linux-aarch64.so.1 --library-path <dirs> <python> ...``):
    # the loader is transparent, and the program it runs is argv[0] here.
    if _basename_stem(tokens[0]).startswith("ld"):
        tokens = _without_dynamic_loader(tokens)
        if not tokens:
            return False
    stem = _basename_stem(tokens[0])
    index = 1
    # --- Console-script form: ".../kirocrew <subcmd>" (or kirocrew.exe on Win)
    if stem == "kirocrew":
        return index < len(tokens) and tokens[index] in _KIROCREW_SERVER_SUBCOMMANDS
    # The match is case-insensitive: the macOS framework build's interpreter
    # basename is "Python" (capital P).
    if not stem.lower().startswith("python"):
        return False

    # Walk the interpreter's own options up to what it runs: ``-m <module>``,
    # ``-c <code>``, ``-`` (stdin) or a script path. Short options cluster
    # (``-sm kiro_crew``), and ``-c`` / ``-m`` / ``-W`` / ``-X`` take the rest
    # of the cluster or the next token as their value.
    while index < len(tokens):
        token = tokens[index]
        if token == "--":
            index += 1
            break
        if token == "-" or not token.startswith("-"):
            break
        if token.startswith("--"):
            index += 2 if token in platform_compat._PYTHON_OPTIONS_WITH_VALUES else 1
            continue
        for offset, flag in enumerate(token[1:], start=2):
            if flag == "c":
                return False
            if flag == "m":
                inline = token[offset:]
                if inline:
                    return _module_is_gateway(inline, tokens, index + 1)
                return index + 1 < len(tokens) and _module_is_gateway(
                    tokens[index + 1], tokens, index + 2
                )
            if f"-{flag}" in platform_compat._PYTHON_OPTIONS_WITH_VALUES:
                # The value is the rest of the cluster, else the next token.
                index += 1 if token[offset:] else 2
                break
        else:
            index += 1

    if index >= len(tokens) or tokens[index] == "-":
        return False
    # --- Script form: "<python> [flags] .../kirocrew <subcmd>" -- a POSIX
    # shebang script, or a Windows venv's ``python.exe ...\kirocrew.exe``.
    return (
        _basename_stem(tokens[index]) == "kirocrew"
        and index + 1 < len(tokens)
        and tokens[index + 1] in _KIROCREW_SERVER_SUBCOMMANDS
    )


def _without_dynamic_loader(tokens: list[str]) -> list[str]:
    """*tokens* from the program a dynamic loader at argv[0] runs.

    :func:`kiro_crew.session_pid_harness._without_dynamic_loader` on text: ``[]``
    for a loader option it does not know, *tokens* unchanged when argv[0] is not a
    loader. Imported in the call: this module's leanness contract (the module
    docstring) keeps it out of this module's import.
    """
    from kiro_crew.session_pid_harness import _without_dynamic_loader as on_bytes

    # UTF-8 with surrogateescape round-trips any text, whatever the filesystem
    # codec: ``process_argv`` decodes ``/proc`` the same way.
    encoded = [token.encode("utf-8", "surrogateescape") for token in tokens]
    rest = on_bytes(encoded)
    if rest is encoded:
        return tokens
    return [token.decode("utf-8", "surrogateescape") for token in rest]


def _module_is_gateway(module: str, tokens: list[str], next_index: int) -> bool:
    """Whether ``-m <module>`` (followed by ``tokens[next_index:]``) boots a gateway.

    The dotted form ``-m kiro_crew.gateway`` names the subcommand itself. The
    plain form ``-m kiro_crew gateway`` has it as argparse's first positional,
    always at *next_index*: only that slot is read, so ``-m kiro_crew run
    gateway`` ("gateway" is a file argument to the task runner) is not a server.
    A composed edition's own module counts too (:func:`_gateway_module_roots`).
    """
    package, _, dotted_subcmd = module.partition(".")
    if package not in _gateway_module_roots():
        return False
    if dotted_subcmd in _KIROCREW_SERVER_SUBCOMMANDS:
        return True
    return next_index < len(tokens) and tokens[next_index] in _KIROCREW_SERVER_SUBCOMMANDS


#: The installed gateway service's identity, per platform. ``LAUNCHD_LABEL``
#: is the launchd Label (``dev.kirocrew.gateway``); ``SERVICE_NAME`` is the
#: systemd unit stem (``kirocrew`` -> ``kirocrew.service``). Read from
#: :mod:`kiro_crew.service.common` lazily inside the attestation helpers so
#: this leaf module does not grow an import edge onto the service controllers.
_SERVICE_LAUNCHD_LABEL = "dev.kirocrew.gateway"
_SERVICE_SYSTEMD_UNIT = "kirocrew.service"


def _service_job_pid() -> int:
    """The pid the OS service manager runs the installed gateway service as.

    ``launchctl print gui/<uid>/dev.kirocrew.gateway``'s ``pid =`` line on
    macOS; ``systemctl show --property=MainPID`` on Linux. ``0`` when the
    service is not loaded/running or cannot be read: an unproven answer
    attests nothing. Never raises.
    """
    try:
        if platform_compat.IS_MACOS:
            target = f"gui/{os.getuid()}/{_SERVICE_LAUNCHD_LABEL}"
            out = subprocess.run(
                ["/bin/launchctl", "print", target],
                capture_output=True, text=True, timeout=5, check=False,
            )
            if out.returncode != 0:
                return 0
            match = re.search(r"^\s*pid = (\d+)\s*$", out.stdout or "", re.MULTILINE)
            pid = int(match.group(1)) if match else 0
            return max(0, pid)
        if platform_compat.IS_LINUX:
            out = subprocess.run(
                ["/bin/systemctl", "show", "--property=MainPID", "--value", _SERVICE_SYSTEMD_UNIT],
                capture_output=True, text=True, timeout=5, check=False,
            )
            if out.returncode != 0:
                return 0
            pid = int((out.stdout or "").strip() or 0)
            return max(0, pid)
    except Exception:  # noqa: BLE001 -- attestation is best-effort; fail closed
        return 0
    return 0


def _service_attested_gateway(pid: int) -> bool:
    """Whether *pid* is this home's installed service gateway, by attestation.

    Two facts, both the host's rather than the process's argv: the OS service
    manager runs *pid* as its gateway job (:func:`_service_job_pid`), AND
    *pid* is the live holder of this home's ``gateway.lock``
    (:func:`kiro_crew.gateway_lock.lock_holder`). Either fact alone proves
    nothing -- a pid can be reused and a lock file outlives its writer -- so
    every unprovable leg is ``False``. POSIX only: Windows has no launchd/
    systemd job to attest with and proves its gateway through the trusted
    executable path instead. Never raises.
    """
    try:
        if not platform_compat.IS_POSIX or pid <= 0:
            return False
        if _service_job_pid() != pid:
            return False
        from kiro_crew.config.paths import config_dir
        from kiro_crew.gateway_lock import lock_holder

        return lock_holder(config_dir()).pid == pid
    except Exception:  # noqa: BLE001 -- attestation is best-effort; fail closed
        return False


def _is_kirocrew_process(pid: int) -> bool:
    """Return ``True`` if *pid* looks like a Kiro Crew gateway process.

    On Linux and macOS it reads the process's arguments with their boundaries
    via :func:`platform_compat.process_argv` (``/proc/<pid>/cmdline`` split on
    its NULs, ``KERN_PROCARGS2``) and defers to :func:`_argv_look_like_kirocrew`:
    a path with a space stays one argument, so it is never split into a program
    and a fragment that reads as ``kirocrew``. Windows has only the
    ``Win32_Process`` command line (the venv ``kirocrew.exe`` re-execs
    ``python.exe``, so the image name alone is ambiguous there), which
    :func:`_args_look_like_kirocrew` classifies.

    A failed read (dead PID, another user's process on macOS, WMI error)
    classifies as "not a match" —
    ``cli_server._stop``'s separate ``listening_pid_tool_available()`` check
    already surfaces the tool-absent case, so this never needs to raise.

    A holder whose command line matches no recognised spelling can still be
    this home's gateway: the installed service may run through a wrapper a
    user renamed (a hook bootstrap, a dev checkout). :func:`_service_attested_gateway`
    proves that case from the service manager's job pid plus this home's
    ``gateway.lock`` -- facts the process cannot forge by choosing its argv --
    so the desktop's port-owner classification and ``kirocrew stop`` agree the
    listener is ours instead of refusing our own service gateway as foreign.
    Attestation is consulted only after the spelling test fails, so the fast
    path for every ordinary gateway is unchanged.
    """
    if platform_compat.IS_WINDOWS:
        # Windows keeps one command-line string. ``process_argv`` splits it with
        # ``shlex`` rules, which keep quotes and give up on an apostrophe; the
        # string classifier splits it by the C runtime's rules (:func:`_windows_argv`).
        if _args_look_like_kirocrew(platform_compat.process_command_line(pid)):
            return True
    else:
        argv = platform_compat.process_argv(pid)
        if argv and _argv_look_like_kirocrew(argv):
            return True
    return _service_attested_gateway(pid)
