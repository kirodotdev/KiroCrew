"""What an MCP spec's declared ``env`` and ``args`` may carry, and how they are written out.

:func:`sanitize_spec_env` drops the keys a config may not set on a process Kiro Crew
spawns: loader and interpreter channels, and the reserved ``KIROCREW_`` namespace.
:func:`emit_env` normalizes a declared ``env`` for a file another process launches
servers from, :func:`expand_spec_args` resolves home and login-name references, and
:func:`spec_launch_command` answers the program a saved command starts.

``kiro_crew.env`` re-exports these names and stays their import path. Its
``spec_env_path`` is read at call time, so a patch on that module reaches
:func:`emit_env` and this module never imports it while loading.
"""

from __future__ import annotations

import logging
import os
from collections.abc import Iterable, Mapping
from typing import Any

from kiro_crew import platform_compat

logger = logging.getLogger("kiro_crew.env")

# Env keys a spec's declared ``env`` must never set on a process WE spawn.
#
# Both families execute attacker-controlled code in the LAUNCHER — the process
# that goes on to establish confinement — so they run before any sandbox exists:
#
# * ``LD_*`` / ``DYLD_*`` are dynamic-loader channels honoured by every
#   ELF/Mach-O binary in the spawn chain, the sandbox wrapper included.
# * The ``PYTHON`` namespace matters because Kiro Crew's Linux sandbox launcher
#   IS a Python process: ``sandbox.namespace_argv`` returns
#   ``[<interpreter>, "-I", "-S", <generated script>, *argv]`` (sandbox_argv.py; under
#   a dynamic loader ``<interpreter>`` is the loader, its options and Python), and
#   that interpreter starts with the env we hand ``Popen``. A declared
#   ``PYTHONPATH`` carrying ``sitecustomize.py`` — or a shadowing ``os.py`` —
#   would be imported at interpreter startup, i.e. before ``unshare`` and before
#   the target is exec'd. ``PYTHONSTARTUP``/``PYTHONHOME`` are the same channel.
#   ``PYTHONUSERBASE`` is too: it relocates user-site, whose ``.pth`` files are
#   EXECUTED during startup.
#
# NOTE the ``PYTHON`` entry covers that whole namespace by prefix, but this is
# still a PREFIX set rather than a general glob: it does not cover ``HOME``,
# which also derives the user-site path when ``PYTHONUSERBASE`` is unset, and
# stripping ``HOME`` from a spec overlay would break servers that legitimately
# need it. The launcher's ``-I -S`` is what
# actually closes that class (site processing never happens, so no ``.pth`` runs
# whatever the paths point at); these prefixes are defense in depth for it and the
# primary control for any future launcher that forgets those flags.
#
# ``PYTHON`` is denied as a NAMESPACE, not as a list of the dangerous names in
# it, for the same reason ``KIROCREW_`` is below: an enumeration cannot cover the
# variable nobody has added yet. ``python3 --help-env`` documents 29 ``PYTHON*``
# variables on 3.12 alone, plus platform-only spellings like
# ``PYTHONEXECUTABLE``, and several are execution channels rather than
# preferences -- ``PYTHONPATH`` places a ``sitecustomize`` module,
# ``PYTHONSTARTUP`` names a file, ``PYTHONBREAKPOINT`` takes a dotted callable
# and imports it, ``PYTHONWARNINGS`` resolves a dotted filter category through
# ``warnings._getcategory``'s ``__import__``, ``PYTHONHOME`` and
# ``PYTHONPLATLIBDIR`` move where the standard library is found. Naming them
# one at a time was tried and did not converge: this set reached six entries by
# accretion while 23 documented siblings stayed open.
#
# The cost is a benign ``PYTHON*`` variable in a spec being refused --
# ``PYTHONUNBUFFERED=1`` on a user's own Python MCP server is the realistic
# example. That is a logged refusal rather than a broken server (see the
# asymmetry note below), and ``denied_spec_env_keys`` names the key so the probe
# explains itself instead of reading as a bug. Every first-party ``PYTHON*`` use
# in this tree sets the variable directly on a child process rather than
# declaring it in a spec ``env``, so none of them route through here.
#
# Prefix-matched, case-insensitively (Windows env is case-insensitive).
#
# KNOWN ASYMMETRY, accepted deliberately: ``emit_env`` does NOT strip these, so
# a kiro-cli session still receives a declared ``PYTHONPATH`` — kiro-cli spawns
# the server itself and no Python launcher of ours is in that chain. A Python
# MCP server configured through ``env.PYTHONPATH`` therefore works in a session
# while its PROBE reports an error, which is a visible, logged inconsistency
# rather than a silent one (each dropped key warns). Closing it properly means
# teaching the launcher to apply child env AFTER confinement, which belongs to
# the sandbox module; letting the variable into the launcher instead would trade
# a reporting inconsistency for arbitrary unsandboxed execution.
_SPEC_ENV_DENIED_PREFIXES: tuple[str, ...] = (
    "LD_",
    "DYLD_",
    "PYTHON",
)

# The env namespace Kiro Crew reserves for ITSELF. A spec-declared ``env`` may
# not set any key in it.
#
# This is an AUTHORIZATION boundary, and it is a different class from the loader
# prefixes above — not a variant of them. Several ``KIROCREW_*`` variables are
# how the gateway tells a process it spawns WHO IS CALLING, and the consumers
# treat them as vouched-for:
#
# * ``KIROCREW_CLI`` — no consumer reads it. It is covered because the deny is on
#   the NAMESPACE rather than on a list of keys, which is the same property that
#   covers the next identity variable somebody adds.
# * ``KIROCREW_SESSION_KEY`` / ``KIROCREW_HOST_PID`` — two of the three sources
#   ``mcp_core._resolve_session_key_strict()`` accepts, chosen precisely because
#   they are, in its own words, sources "the gateway authors and an agent cannot
#   write". A spec overlay authoring one makes that claim false, which is worse
#   than the loader class: it corrupts the resolver the ownership checks are
#   built on rather than the process that hosts them. These two are the live
#   reason this boundary exists.
# * ``KIROCREW_OWNER_ID`` / ``KIROCREW_INTERNAL_SECRET`` — the Slack owner
#   identity and the loopback shared secret. ``cron_script`` already denies these
#   two on its own path; putting them here extends the same control to the probe,
#   which had no such deny.
#
# Denying the NAMESPACE rather than those five keys is deliberate. Dozens of
# ``KIROCREW_*`` variables are read across the tree today, several of them
# security-relevant beyond identity (sandbox level, approval mode, admission
# policy), and a key-by-key list fails open for the next one somebody adds —
# the reviewable property we want is "a config cannot author our namespace",
# which a prefix states and a list only approximates.
#
# Nothing legitimately needs the namespace in a spec overlay. Every caller of
# this sanitizer builds its child env from ``os.environ`` FIRST and overlays the
# spec on top (``cron_script._clean_cron_env()``, ``mcp_discovery``'s
# ``dict(os.environ)``), so a gateway-authored ``KIROCREW_*`` value is INHERITED
# either way. Denying it here removes only a config file's ability to OVERRIDE
# one — exactly the capability being abused, and nothing else. Kiro Crew's own
# spawn paths set these variables directly on the child env (``apps.backend``'s
# ``KIROCREW_APP_NAME``, the gateway's ``KIROCREW_MCP_TARGET_*``). App MCP
# registration also puts some in an app entry's ``env`` (the host CLI pin's home,
# the app's name and data folder); a server this sanitizes starts without them.
#
# Prefix-matched case-insensitively, like the loader set above.
_SPEC_ENV_RESERVED_PREFIXES: tuple[str, ...] = ("KIROCREW_",)


def sanitize_spec_env(
    pairs: Iterable[tuple[str, str]], *, pinned: Mapping[str, str] | None = None
) -> dict[str, str]:
    """Drop loader-injection and reserved-namespace keys from a spec env.

    For paths that let a config-declared ``env`` reach a child process. Two
    shapes qualify and both are covered: a spawn path that launches the child
    ITSELF (the probe), and a path that EMITS the env into an agent spec for
    ``kiro-cli`` to launch from (``agent._enforce_managed_mcp_ownership``, for
    a managed server's entry merged out of the agent-writable
    ``agent.json``). The launcher's identity does not change the argument --
    what matters is that config-file text becomes a child's environment.

    That second caller does NOT disturb the ``emit_env`` asymmetry noted above.
    The asymmetry protects a USER'S OWN Python MCP server, which may
    legitimately be configured through ``env.PYTHONPATH``; the managed
    population is ours, its ``command``/``args`` are ours, and it runs as the
    entry point holding the internal API secret, so no declared loader or
    namespace variable on it is legitimate in the first place.

    The declared env is config-file
    text -- the same trust level as the command itself, which those paths
    already refuse to run unsandboxed -- so a key that executes code in the
    launcher before confinement is established must not pass through.

    Two independent classes are dropped, for two different reasons:

    * ``_SPEC_ENV_DENIED_PREFIXES`` — loader/interpreter channels that execute
      code in the launcher before confinement exists.
    * ``_SPEC_ENV_RESERVED_PREFIXES`` — Kiro Crew's own namespace, which carries
      the caller identity our authorization checks read. Sandboxing does not
      mitigate this one at all: confinement bounds what the child may touch, not
      whose jobs Kiro Crew believes the child is entitled to. That is why "the
      command is equally config-authored, and it runs sandboxed" does not settle
      this class the way it settles the command itself. This prefix set is depth,
      not the authorization control, and it cannot be: it stops the ``env`` block
      from spelling an identity key, while the same config's ``command`` field
      reaches the identical consumer (``sh -c 'KIROCREW_SESSION_KEY=... exec
      ...'``). The control belongs at the CONSUMER, which must not grant
      authority from ambient environment at all. Keep this set regardless:
      ``KIROCREW_SESSION_KEY`` / ``KIROCREW_HOST_PID`` have legitimate producers,
      so for them the consumer-side answer is a strict resolver, and this prefix
      keeps a config out of the overlay it reads.

    Matching is case-INSENSITIVE on purpose: Windows environment variables
    are case-insensitive, so ``pythonpath`` reaches Python exactly like
    ``PYTHONPATH`` there. On POSIX a lowercase spelling is inert, and
    dropping it anyway costs a benign oddly-named variable at most — the
    asymmetry (fail closed everywhere vs. bypass on one OS) decides it.
    Dropped keys are logged at WARNING: a spec relying on one is broken by
    policy, not by accident, and silence would read as the credential-drop
    bug this sanitizer's caller exists to fix.

    An entry whose key or value is not a string is dropped for a different
    reason -- not policy but type. The signature promises ``str -> str`` and
    every caller builds ``pairs`` from parsed JSON, so without this the
    ill-typed value reaches an emitted spec whose schema is a string map.

    *pinned* is the env Crew writes on its own managed entries
    (``agent._managed_mcp_env``). A reserved entry equal to one of those pairs,
    in key spelling and value, is still dropped, but without the WARNING: it is
    Crew's own value read back (the ``KIROCREW_HOME`` pin the last rebuild
    wrote), not a config declaring the namespace. Only the log differs; the
    returned mapping is the same with or without *pinned*.
    """
    from kiro_crew.spec_env_launch_hints import launch_hint

    pinned = pinned or {}
    out: dict[str, str] = {}
    for key, value in pairs:
        # Honor this function's own str -> str signature. Every caller builds
        # `pairs` from parsed JSON, where a value may be any JSON type, so an
        # `env` of {"PORT": 3000} would otherwise be copied through into an
        # emitted spec whose schema is a string map -- and a spec kiro-cli
        # rejects costs the user every Crew MCP tool, from one mistyped config
        # value. Dropped rather than coerced with str(), matching how a
        # malformed non-dict `env` is dropped by the managed-entry caller: a
        # value we invent is not the one the user wrote. A non-string KEY is
        # unreachable from JSON (object keys are always strings) but would
        # crash `key.upper()` below, so it is guarded in the same place.
        if not isinstance(key, str) or not isinstance(value, str):
            logger.warning(
                "dropping spec env entry %r: keys and values must be strings, got "
                "key %s and value %s",
                key,
                type(key).__name__,
                type(value).__name__,
            )
            continue
        folded = key.upper()
        if any(folded.startswith(p) for p in _SPEC_ENV_DENIED_PREFIXES):
            logger.warning("dropping spec env key %r: loader/interpreter injection channel", key)
            continue
        if not launch_hint(folded) and any(
            folded.startswith(p) for p in _SPEC_ENV_RESERVED_PREFIXES
        ):
            if pinned.get(key) == value:
                continue
            # Distinct message on purpose: reporting a forged KIROCREW_CLI as a
            # "loader injection channel" would send the next reader looking for a
            # sandbox-escape that is not there, and hide the one that is.
            logger.warning(
                "dropping spec env key %r: the KIROCREW_ namespace is reserved for "
                "the gateway's own caller-identity channel and cannot be declared "
                "by a config",
                key,
            )
            continue
        out[key] = value
    return out


def denied_spec_env_keys(env: "Mapping[str, object]") -> list[str]:
    """The keys :func:`sanitize_spec_env` would drop from *env*, in spec order.

    Exists so a caller can EXPLAIN itself. The sanitizer's WARNING lands in the
    gateway log, which is not where someone staring at a red status badge is
    looking: a Python server configured through ``env.PYTHONPATH`` probes as an
    error while working fine in a session, and without naming the dropped key
    that reads as a probe bug rather than a policy decision.

    Deliberately covers the LOADER prefixes only, not
    ``_SPEC_ENV_RESERVED_PREFIXES``. The consumer
    (``mcp_discovery._note_denied_env``) tells the reader the drop happens
    because the key "execute[s] in the sandbox launcher before confinement, so
    the probe cannot honour them — a session still does", and every clause of
    that is false for a reserved key: it is not a launcher-execution channel, and
    a session must not honour a forged caller identity either. Reserved-namespace
    drops are therefore log-only. A spec declaring one is a policy violation to
    be recorded, not a working server to be apologised to — so this stays the
    "here is why your legitimate config was refused" surface, and does not become
    a hint sheet for the identity boundary.
    """
    return [
        k
        for k in env
        if isinstance(k, str) and any(k.upper().startswith(p) for p in _SPEC_ENV_DENIED_PREFIXES)
    ]


def spec_path_key(env: "Mapping[str, object]") -> str | None:
    """The key under which *env* declares a PATH, or ``None``.

    A spec written on Windows legitimately says ``"Path"``; an exact lookup
    would miss it and the fragment would REPLACE the child's inherited PATH.
    Matched case-insensitively on every platform, since a config authored on
    Windows may be copied to a POSIX host. The caller's key is returned to read
    the value; :func:`emit_env` writes the result under canonical ``PATH``.
    With BOTH spellings present, exact ``PATH`` wins, as a POSIX child would.
    """
    if "PATH" in env:
        return "PATH"
    for key in env:
        if isinstance(key, str) and key.upper() == "PATH":
            return key
    return None


def emit_env(env: dict) -> dict:
    """Normalize an MCP spec's ``env`` for emission into a consumed config file.

    The one normalization point for every surface another process launches MCP
    servers from: the agent config (kiro-cli), the kiro-global ``mcp.json``
    (ACP runtime) and the Claude Code ``~/.mcp.json`` sidecar. Each applies a
    declared ``env`` per key (see :func:`spec_env_path`), so a writer that skips
    expansion starts a server that works under the probe and dies in a session.

    Returns a NEW dict; the caller's env is never mutated. A STRING ``PATH``,
    empty included, is expanded via :func:`spec_env_path` as the probe does (raw
    ``""`` would give the child NO path). A NON-string passes through verbatim
    so the consumer's own rejection surfaces the config error. Other keys pass
    through untouched.

    The key is found case-insensitively (:func:`spec_path_key`) and emitted as
    canonical ``PATH``, alternate spellings dropped: the probe applies it as
    ``PATH``, the only spelling a POSIX child honours. Nothing is lost on POSIX,
    since the expansion appends the inherited PATH.
    """
    key = spec_path_key(env)
    if key is None:
        return dict(env)
    path = env[key]
    if not isinstance(path, str):
        # Malformed value: pass the whole env through untouched, author's
        # spelling included, so the config error stays visible.
        return dict(env)
    from kiro_crew.env import spec_env_path

    out = {k: v for k, v in env.items() if not (isinstance(k, str) and k.upper() == "PATH")}
    out["PATH"] = spec_env_path(path)
    return out


#: The variables a stdio MCP ``args`` element may reference. Only home and
#: login-name spellings: kiro-cli expands ``${VAR}`` in a declared ``env`` map
#: but never in ``args``, so a launch path written as ``${HOME}/...`` reaches
#: the child literally. Any wider set would put an arbitrary variable's VALUE on
#: argv (world-readable through ``/proc/<pid>/cmdline``) and into the emitted
#: agent spec, which agents can write -- a spec naming
#: ``${AWS_SECRET_ACCESS_KEY}`` must stay a literal.
_SPEC_ARG_VARS = frozenset({"HOME", "USER", "LOGNAME", "USERPROFILE", "USERNAME"})


def expand_spec_args(args: Any, *, server: str | None = None) -> Any:
    """Resolve home and login-name references in a stdio MCP spec's ``args``.

    Uses the gateway's declared-env expander with a source holding only
    :data:`_SPEC_ARG_VARS`, so any other name stays literal. A set-but-empty
    variable is left out too, so ``${HOME}/x`` never collapses to ``/x``. Plain
    text substitution, never a shell. The import is function-local because the
    rewriter imports this module.

    On Windows a missing ``HOME``/``USER`` is filled from ``USERPROFILE``/
    ``USERNAME``, so a POSIX-written ``${HOME}`` resolves to the same home
    ``Path.home()`` uses there instead of reaching the child literally.

    Returns a NEW list, leaving the caller's config untouched. Non-string
    elements and a non-list ``args`` pass through, so a malformed spec keeps
    its own error.
    """
    if not isinstance(args, list):
        return args
    from kiro_crew.mcp_gateway.rewriter import _expand_env_placeholders

    source = {name: value for name in _SPEC_ARG_VARS if (value := os.environ.get(name))}
    # The twins are read from this filtered source, so no name outside
    # _SPEC_ARG_VARS is read and no other value reaches argv.
    source.update(windows_twin_fills(source))
    return [
        _expand_env_placeholders(a, source=source, server=server) if isinstance(a, str) else a
        for a in args
    ]


def spec_launch_command(command: Any, *, server: str | None = None) -> Any:
    """The program a saved *command* starts: names expanded, then a moved runtime followed.

    In that order, because ``platform_compat.current_bundle_command`` follows only an
    absolute path, and one saved under ``${HOME}`` is absolute once expanded. The spec
    rebuild, the probe, its lock and its fingerprint share this step, so they agree on
    the file. A non-string passes through. Blocking: filesystem stats.
    """
    if not isinstance(command, str):
        return command
    return platform_compat.current_bundle_command(expand_spec_args([command], server=server)[0])


def windows_twin_fills(source: Mapping[str, str]) -> dict[str, str]:
    """The ``HOME``/``USER`` values *source* lacks, read from their Windows twins.

    Windows keeps the home and login name in ``USERPROFILE``/``USERNAME`` and the
    process may have no ``HOME``/``USER``, so a POSIX-written ``${HOME}`` would
    stay literal. A name missing or empty in *source* is filled from its twin,
    the one home ``Path.home()`` resolves there (see managed_mcp.py's
    ``_HOME_DERIVING_ENV_KEYS``); a set one still wins. ``{}`` off Windows.
    """
    if not platform_compat.IS_WINDOWS:
        return {}
    return {
        name: value
        for name, twin in (("HOME", "USERPROFILE"), ("USER", "USERNAME"))
        if not source.get(name) and (value := source.get(twin))
    }
