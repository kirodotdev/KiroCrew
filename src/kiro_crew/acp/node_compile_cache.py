"""Node's on-disk compile cache for the agent engine.

The agent engine is a Node.js process running one ~15 MB JavaScript bundle.
Without a cache, every engine start parses and compiles that bundle. Node 22
keeps a compile cache when ``NODE_COMPILE_CACHE`` names a directory: a process
that exits writes it, and a later start reads it instead of compiling.

A cache entry is code the engine runs, and Node checks an entry only against
the source's length and CRC values anyone can compute. So the cache must not
live where a sandboxed agent can write, or an agent could plant code that every
later engine runs. It lives under the ``engines`` leaf, which the OS sandbox
mounts READ-ONLY (``sandbox_leaves._CREW_READONLY_LEAVES``), one directory per
route so a writer on one route cannot reach the other:

``<data home>/engines/node-compile/kas-bundle``
    Crew's own engine bundle (``agent.kas_bundle``). Its engine is sealed too,
    so the gateway fills this cache itself (:func:`ensure_engine_bundle_cache`),
    by running that sealed bundle once INSIDE the OS sandbox (strict mode, one
    writable scratch under the runtime parent, everything else read-only or
    hidden) and then relocating the entries the engine wrote in its scratch into
    this read-only cache. The engine never runs outside the sandbox; with no
    sandbox backend the prewarm is skipped (fail closed). That run loads modules
    only from inside the engine bundle directory (:data:`_CONFINE_BOOTSTRAP`) as
    a second layer, so a module an agent planted in a parent ``node_modules``
    cannot run in it. Sandboxed engines only read the cache; Node ignores a write
    that fails. Node keeps one tag directory per Node version in it; at every
    bundle spawn the gateway removes, off the spawn path, every tag directory of
    a Node version other than the engine's (a Node child the engine started where
    it could write, or an earlier engine pin), never following a link. Each
    prewarm also removes, from the tag it filled, the entries of earlier engine
    builds (each installs to its own path, and Node keys an entry by that path).
    Where the prewarm cannot run at all, the engine fills the cache itself, and
    entries unused for a month are removed instead.

``<data home>/engines/node-compile/kiro-cli``
    kiro-cli's own engine. Its binary and bundle sit in the user's home, which
    a sandboxed agent can write, so the gateway never runs them outside the
    sandbox to fill a cache. The variable is set only when the effective
    sandbox tier is ``off``: then nothing is sealed, the engine fills the cache
    itself, and a planted entry gives an agent nothing it did not already have.
    Crew does not know which Node version that engine runs, so at every spawn
    the gateway removes, off the spawn path, each entry here that was neither
    read nor written for a month, at any tier.

Fill-only: a value the environment already carries (an empty one included) is
the operator's, and ``NODE_DISABLE_COMPILE_CACHE`` turns it off. Nothing here
may fail a spawn: any error leaves the variable unset.
"""

from __future__ import annotations

import hashlib
import logging
import os
import re
import shutil
import stat
import subprocess
import tempfile
import threading
import time
from collections.abc import Callable, MutableMapping
from pathlib import Path

from kiro_crew import platform_compat
from kiro_crew.edition_locks import runtime_fabric_on

logger = logging.getLogger(__name__)

__all__ = ["apply_node_compile_cache", "ensure_engine_bundle_cache"]

NODE_COMPILE_CACHE_ENV = "NODE_COMPILE_CACHE"
#: Node's own switch that disables the cache even when a directory is named.
NODE_DISABLE_COMPILE_CACHE_ENV = "NODE_DISABLE_COMPILE_CACHE"
_CACHE_LEAF = "node-compile"
ROUTE_ENGINE_BUNDLE = "kas-bundle"
ROUTE_KIRO_CLI = "kiro-cli"
#: The engine exits on stdin EOF after loading; a slow host gets this long.
_PREWARM_TIMEOUT_SECS = 120
_STAMP_PREFIX = ".prewarmed-"

#: Relocation bounds. The gateway moves the compile cache the sandboxed engine
#: wrote in its scratch into the read-only ``engines`` leaf. V8 does not integrity-
#: check a cache entry (only the source's length and computable CRCs), so the
#: gateway must refuse to relocate anything that is not a plain, bounded,
#: well-named cache file -- a symlink, a hardlink, an over-size or over-count tree,
#: or a stray name -- and discard the whole batch rather than relocate a doubtful
#: one. This is defense-in-depth: the scratch is gateway-owned under the sandbox's
#: read-only ``run`` parent, so a sandboxed agent cannot write it in the first place.
_CACHE_TAG_RE = re.compile(r"^v[0-9]+\.[0-9]+\.[0-9]+[A-Za-z0-9._+-]*$")
_CACHE_NAME_RE = re.compile(r"^[A-Za-z0-9._-]+$")
_MAX_CACHE_FILE_BYTES = 16 * 1024 * 1024
_MAX_CACHE_TOTAL_BYTES = 128 * 1024 * 1024
_MAX_CACHE_FILES = 8192
_MAX_CACHE_DEPTH = 8
#: An entry neither read nor written for this long is removed where the engine
#: writes its own cache (the kiro-cli route; Crew's engine where its prewarm
#: cannot run).
_UNUSED_ENTRY_SECS = 30 * 24 * 60 * 60

#: A CommonJS module Node loads (``--require``) before the engine during the
#: prewarm ONLY, as a SECOND layer behind the OS sandbox: the prewarm runs the
#: engine inside a strict sandbox, and this bootstrap defends even if that
#: boundary were weakened. Node's default resolution walks up from the bundle's
#: real path into every parent ``node_modules`` directory, and also consults
#: ``$HOME/.node_modules`` and ``$HOME/.node_libraries``. This filters the final
#: lookup list of both ``_nodeModulePaths`` (the parent walk) and
#: ``_resolveLookupPaths`` (which adds the home paths) down to the engine bundle
#: root, so a bare name the bundle does not vendor -- ``long`` and ``bufferutil``
#: are optional and absent -- fails to resolve instead of reaching any directory
#: outside the bundle. The engine already tolerates that MODULE_NOT_FOUND, so it
#: still starts. Real engine spawns run inside the sandbox and are not given this.
_CONFINE_BOOTSTRAP = """'use strict';
const Module = require('module');
const path = require('path');
const fs = require('fs');
let main = process.argv[1] || '';
try { main = fs.realpathSync(main); } catch (e) {}
const sep = path.sep;
const at = main.indexOf(sep + 'node_modules' + sep);
const root = at >= 0 ? main.slice(0, at) : path.dirname(main);
const prefix = root + sep;
function inside(dir) { return dir === root || dir.indexOf(prefix) === 0; }
const nodeModulePaths = Module._nodeModulePaths;
Module._nodeModulePaths = function (from) {
  return nodeModulePaths.call(this, from).filter(inside);
};
const resolveLookupPaths = Module._resolveLookupPaths;
Module._resolveLookupPaths = function (request, parent) {
  const paths = resolveLookupPaths.call(this, request, parent);
  return Array.isArray(paths) ? paths.filter(inside) : paths;
};
"""
_CONFINE_BOOTSTRAP_NAME = "confine.cjs"

#: The name of the background prewarm thread; the test floor joins it by this name.
PREWARM_THREAD_NAME = "node-compile-prewarm"
_prewarm_lock = threading.Lock()
_prewarm_started: set[str] = set()
#: True while a prune thread runs; at most one at a time per process.
_prune_running = False
_linked_cache_logged = False


def node_compile_cache_dir(route: str) -> str:
    """``<data home>/engines/node-compile/<route>``."""
    from kiro_crew.acp.kas_bundle import KAS_BUNDLE_ENGINES_LEAF
    from kiro_crew.config.paths import data_home

    return str(data_home() / KAS_BUNDLE_ENGINES_LEAF / _CACHE_LEAF / route)


def _writable_dir(path: str) -> bool:
    """Create *path* if missing; True only when it is a directory we can write."""
    try:
        os.makedirs(path, mode=0o700, exist_ok=True)
    except OSError:
        return False
    return os.path.isdir(path) and os.access(path, os.W_OK | os.X_OK)


def _sandbox_is_off() -> bool:
    """True only when the tier a spawn will actually get is ``off``."""
    from kiro_crew.sandbox_tiers import configured_sandbox_mode, effective_sandbox_mode

    return effective_sandbox_mode(configured_sandbox_mode()) == "off"


def apply_node_compile_cache(env: MutableMapping[str, str], *, engine_bundle: bool = False) -> None:
    """Set ``NODE_COMPILE_CACHE`` in *env* when it is unset and the route allows it.

    *engine_bundle* is True for a spawn of Crew's own engine bundle. Mutates
    *env* in place. Does file IO, so callers run it off the event loop, as they
    already do for the other kiro-cli env defaults. Every call, whatever the
    route, also starts the age prune of the kiro-cli route when that directory
    exists, so it empties out after the variable stops being set there.
    """
    try:
        kiro_cli = node_compile_cache_dir(ROUTE_KIRO_CLI)
        if os.path.isdir(kiro_cli):
            _start_prune(_prune_unused, (kiro_cli,))
    except Exception:  # an unresolvable data home must not break a spawn
        logger.debug("node compile cache: kiro-cli route unavailable", exc_info=True)
    if NODE_COMPILE_CACHE_ENV in env or NODE_DISABLE_COMPILE_CACHE_ENV in env:
        return
    try:
        if engine_bundle:
            path = node_compile_cache_dir(ROUTE_ENGINE_BUNDLE)
            # Only the gateway's prewarm creates it; a sandboxed engine reads it.
            if os.path.isdir(path):
                env[NODE_COMPILE_CACHE_ENV] = path
            return
        if not _sandbox_is_off():
            return
        path = node_compile_cache_dir(ROUTE_KIRO_CLI)
    except Exception:  # a data home or tier that cannot be resolved must not break a spawn
        logger.debug("node compile cache: route unavailable", exc_info=True)
        return
    if not _writable_dir(path):
        logger.debug("node compile cache: %s is not writable, leaving it unset", path)
        return
    env[NODE_COMPILE_CACHE_ENV] = path


def _stamp_name(argv: list[str]) -> str:
    """A name that changes whenever the engine's node or bundle file changes."""
    parts = []
    for item in argv:
        try:
            st = os.stat(item)
        except OSError:
            parts.append(item)
            continue
        parts.append(f"{item}\0{st.st_size}\0{st.st_mtime_ns}")
    return _STAMP_PREFIX + hashlib.sha256("\0\0".join(parts).encode("utf-8")).hexdigest()[:16]


def _confined_prewarm_argv(argv: list[str], bootstrap: str) -> list[str]:
    """``argv`` with a ``--require`` of the confinement bootstrap among the node flags.

    The flag goes right after the node binary so it precedes the engine script,
    which is where Node reads ``--require``. The engine's own flags and arguments
    keep their order.
    """
    return [argv[0], "--require", bootstrap, *argv[1:]]


def _validated_cache_entry(cache_build: str) -> list[str]:
    """The tag directories under *cache_build* safe to relocate, or [] on any doubt.

    Checks every entry with ``lstat`` (never following a link): each top-level entry
    is a real directory with a Node compile-cache version-tag name, and everything
    under it is a real subdirectory or a plain regular file (one link, bounded size,
    plain name), within a depth, count and total-size budget. Any violation returns
    ``[]`` so the caller relocates nothing -- a tampered or surprising scratch is
    discarded whole, never half-copied into the read-only cache.
    """
    try:
        names = sorted(os.listdir(cache_build))
    except OSError:
        return []
    total = 0
    count = 0
    for name in names:
        if not _CACHE_TAG_RE.match(name):
            return []
        tag = os.path.join(cache_build, name)
        try:
            if not stat.S_ISDIR(os.lstat(tag).st_mode):
                return []
        except OSError:
            return []
        base_depth = tag.rstrip(os.sep).count(os.sep)
        for root, dirs, files in os.walk(tag):
            if root.rstrip(os.sep).count(os.sep) - base_depth > _MAX_CACHE_DEPTH:
                return []
            for entry in (*dirs, *files):
                path = os.path.join(root, entry)
                try:
                    st = os.lstat(path)
                except OSError:
                    return []
                if stat.S_ISDIR(st.st_mode):
                    continue  # a real subdirectory; os.walk (followlinks=False) descends it
                if not stat.S_ISREG(st.st_mode) or st.st_nlink != 1:
                    return []  # symlink, hardlink, fifo, device, socket
                if not _CACHE_NAME_RE.match(entry):
                    return []
                if st.st_size > _MAX_CACHE_FILE_BYTES and not (
                    runtime_fabric_on() and entry.startswith("compiled-")
                ):
                    return []  # with the fabric on, the engine's compiled code is larger
                total += st.st_size
                count += 1
                if count > _MAX_CACHE_FILES or total > _MAX_CACHE_TOTAL_BYTES:
                    return []
    return names


def _relocate_prewarm_cache(cache_build: str, cache: str, stamp: str = "") -> set[str]:
    """Merge validated compile-cache files from the scratch into the engines cache.

    Returns this build's cache files in *cache* afterward (empty: none). Validation
    refuses the whole batch on any doubt. Files are merged at the FILE level, not
    by moving the tag directory whole: a bundle update keeps the same Node runtime
    tag directory but produces new entry files, so moving only when the tag dir is
    absent would discard the updated build's cache. Node keys an entry by the
    compiled file's path and validates it against the content; each engine version
    installs to its own directory, so an entry whose name is already present holds
    the same content and is left as is, and every other file in a tag this run
    filled is an earlier build's, which no engine reads again: it is removed
    (:func:`_drop_earlier_builds`). ``os.rename`` is atomic and same-filesystem
    (scratch and cache both sit under the data home). *stamp* is this build's.
    """
    present: set[str] = set()
    for name in _validated_cache_entry(cache_build):
        src_tag = os.path.join(cache_build, name)
        dest_tag = os.path.join(cache, name)
        kept: set[str] = set()
        try:
            for root, _dirs, files in os.walk(src_tag):
                rel = os.path.relpath(root, src_tag)
                dest_root = dest_tag if rel == "." else os.path.join(dest_tag, rel)
                for fname in files:
                    dest_file = os.path.join(dest_root, fname)
                    if not os.path.exists(dest_file):  # else same engine path, same content
                        os.makedirs(dest_root, mode=0o700, exist_ok=True)
                        os.rename(os.path.join(root, fname), dest_file)
                    kept.add(dest_file)
        except OSError:
            logger.info("node compile cache: could not relocate %s", name, exc_info=True)
        else:
            _drop_earlier_builds(cache, name, kept, stamp)
        present |= kept
    return present


def _drop_earlier_builds(cache: str, name: str, kept: set[str], stamp: str) -> None:
    """Remove every regular file of the tag *name* not in *kept*, other builds' stamps first.

    The stamps go first, so a build whose entries are gone is prewarmed again
    rather than trusted, and again after, for a build that stamped meanwhile. A
    link or junction in place of *cache* or the tag is not entered. Never raises.
    """
    try:
        if name not in (_listed_cache_tags(cache) or ()):
            return
        stale = [
            path
            for root, _dirs, files in os.walk(os.path.join(cache, name))
            for path in (os.path.join(root, fname) for fname in files)
            if path not in kept
        ]
        if not stale:
            return
        _unlink_other_stamps(cache, stamp)
        for path in stale:
            _unlink_regular(path)
        _unlink_other_stamps(cache, stamp)
    except Exception:
        logger.debug("node compile cache: could not drop earlier builds", exc_info=True)


#: The Windows variables Node needs to start at all, carried into the prewarm on
#: Windows only. Without ``SystemRoot`` Node cannot seed its CSPRNG and aborts
#: (exit status 134) before it loads the engine. Location hints, not secrets.
_WINDOWS_STARTUP_ENV_KEYS = frozenset({"SystemRoot", "WINDIR"})


def _windows_startup_env(environ: MutableMapping[str, str]) -> dict[str, str]:
    """The :data:`_WINDOWS_STARTUP_ENV_KEYS` entries of *environ*; empty off Windows."""
    if not platform_compat.IS_WINDOWS:
        return {}
    return {
        key: value
        for key, value in environ.items()
        if platform_compat.env_key_allowed(key, _WINDOWS_STARTUP_ENV_KEYS)
    }


def prewarm_engine_bundle_cache(
    argv: list[str], cache: str | None = None, node_version: str = ""
) -> bool:
    """Run the sealed engine once, inside the OS sandbox, so Node writes its compile cache.

    The engine NEVER runs outside the OS sandbox. The gateway wraps the spawn
    with :func:`kiro_crew.sandbox_spawn.sandboxed_spawn_argv` in ``strict`` mode:
    the engine's own sealed bundle stays readable (the ``engines`` leaf is mounted
    read-only), one scratch dir under ``<data home>/run`` is the only writable
    path, and the home, credential and workspace trees are hidden. With no sandbox
    backend the wrap raises and this returns False (fail closed), never a spawn
    outside the sandbox. The engine writes its compile cache into that scratch; the
    gateway -- not the engine -- then relocates the entries into the read-only
    ``engines`` cache *cache*, which the sandbox never let the engine write. stdin
    is at EOF so the engine loads and exits. True when the cache was written and
    stamped.

    The ``--require`` bootstrap, the empty home and the unique scratch stay as a
    second layer, but the sandbox is the primary boundary.

    *cache* is the directory to fill. The background prewarm passes the one its
    caller resolved, so the worker thread never reads the data home itself. With
    a *node_version* (the engine's, without the ``v``), the run counts only when a
    tag of that version is in *cache* afterwards. One that succeeds takes its
    build out of the per-process "started" set, so a later loss of its tags
    prewarms it again in the same process.
    """
    from kiro_crew.config.paths import data_home
    from kiro_crew.sandbox import run_limited
    from kiro_crew.sandbox_spawn import sandboxed_spawn_argv

    if cache is None:
        cache = node_compile_cache_dir(ROUTE_ENGINE_BUNDLE)
    stamp = _stamp_name(argv)
    if not _writable_dir(cache):
        return False
    if os.path.exists(os.path.join(cache, stamp)):  # another process filled it meanwhile
        with _prewarm_lock:
            _prewarm_started.discard(stamp)
        return True
    # The prewarm's one writable path. It sits under <data home>/run, the runtime
    # parent the sandbox lets a child's own scratch be carved writable; the engines
    # leaf cannot be carved, so the engine writes its cache here and the gateway
    # relocates it afterward. Unique per process, so two concurrent prewarms never
    # share a path.
    run_parent = os.path.join(str(data_home()), "run", "node-prewarm")
    try:
        os.makedirs(run_parent, mode=0o700, exist_ok=True)
        scratch = tempfile.mkdtemp(prefix="kirocrew-node-prewarm-", dir=run_parent)
    except OSError:
        logger.info("node compile cache: prewarm scratch unavailable", exc_info=True)
        return False
    cleanup: str | None = None
    kept: set[str] = set()
    try:
        bootstrap = os.path.join(scratch, _CONFINE_BOOTSTRAP_NAME)
        with open(bootstrap, "w", encoding="utf-8") as handle:
            handle.write(_CONFINE_BOOTSTRAP)
        cache_build = os.path.join(scratch, "cache")
        os.makedirs(cache_build, mode=0o700, exist_ok=True)
        env = {
            **_windows_startup_env(os.environ),
            "PATH": os.defpath,
            "HOME": scratch,
            NODE_COMPILE_CACHE_ENV: cache_build,
        }
        if runtime_fabric_on():
            from kiro_crew.acp import kas_engine_start_fabric  # noqa: PLC0415 -- on only

            kas_engine_start_fabric.prepare_warm_up(env)
        try:
            wrapped, spawn_env, cleanup = sandboxed_spawn_argv(
                _confined_prewarm_argv(argv, bootstrap),
                mode="strict",
                env=env,
                extra_writable_dirs=(scratch,),
            )
        except RuntimeError:
            # No OS sandbox backend. Fail closed: never run the engine unsandboxed.
            # The strict wrap raises SandboxUnavailableError (a RuntimeError) on a
            # host with no backend. first_party_fixed_argv is NOT passed on
            # purpose: that flag would let the wrap hand back an unconfined argv
            # on a backend-less host, which is the one thing this prewarm must
            # never do -- the cache it would write then runs in every later
            # sandboxed engine.
            logger.info("node compile cache: no sandbox backend, skipping prewarm", exc_info=True)
            # Then the engine fills this cache itself and writes back what ages out.
            # A stamp means a prewarm filled it, for engines that may not write back.
            if not any(name.startswith(_STAMP_PREFIX) for name in os.listdir(cache)):
                _remove_unused_entries(cache)
            return False
        # run_limited applies the kernel RLIMIT ceiling AFTER exec (via the spawn
        # shim), so this synchronous spawn from a gateway worker thread does not
        # fork() the multi-threaded gateway through a preexec_fn. Limits are the
        # same the shared preexec would set (the default "tool" profile).
        run_limited(
            wrapped,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            env=spawn_env,
            cwd=scratch,
            timeout=_PREWARM_TIMEOUT_SECS,
            check=True,
        )
        # The engine ran sandboxed and wrote its cache into the scratch. The
        # gateway (trusted, not the engine) relocates the entries into the
        # read-only engines cache, validating each one and discarding the whole
        # batch on any doubt (V8 does not integrity-check a cache entry).
        kept = _relocate_prewarm_cache(cache_build, cache, stamp)
        if not kept:
            return False
    except (OSError, subprocess.SubprocessError):
        logger.info("node compile cache: engine prewarm failed", exc_info=True)
        return False
    finally:
        if cleanup:
            try:
                os.unlink(cleanup)
            except OSError:
                pass
        shutil.rmtree(scratch, ignore_errors=True)
    if node_version:
        if not _has_own_tag(_tag_dirs(cache), node_version):
            return False
    elif not any(entry.is_dir() for entry in Path(cache).iterdir()):
        return False
    try:
        Path(cache, stamp).touch(mode=0o600)
    except OSError:
        return False
    if not all(os.path.exists(path) for path in kept):
        # Another build's prewarm removed them meanwhile; the stamp would trust a cold build.
        _unlink_regular(os.path.join(cache, stamp))
        return False
    with _prewarm_lock:
        _prewarm_started.discard(stamp)
    return True


def _tag_dirs(cache: str) -> list[str] | None:
    """The top-level Node version-tag directories in *cache*; None when it cannot be listed.

    A name counts only when it matches :data:`_CACHE_TAG_RE` and is a real
    directory by ``lstat``, never a symlink or a junction.
    """
    try:
        names = os.listdir(cache)
    except OSError:
        return None
    return [name for name in names if _CACHE_TAG_RE.fullmatch(name) and _is_real_dir(cache, name)]


def _is_real_dir(cache: str, name: str) -> bool:
    path = os.path.join(cache, name)
    try:
        return stat.S_ISDIR(os.lstat(path).st_mode) and not platform_compat.is_link_or_junction(
            path
        )
    except OSError:
        return False


def _has_own_tag(tags: list[str] | None, node_version: str) -> bool:
    return any(tag.startswith(f"v{node_version}-") for tag in tags or ())


def _unlink_regular(path: str) -> None:
    """Remove *path* when it is a regular file by ``lstat``. Never raises."""
    try:
        if stat.S_ISREG(os.lstat(path).st_mode):
            os.unlink(path)
    except OSError:
        logger.debug("node compile cache: could not remove %s", path, exc_info=True)


def _unlink_other_stamps(cache: str, stamp: str) -> None:
    """Remove every ``.prewarmed-*`` stamp in *cache* but *stamp*. Never raises."""
    try:
        names = os.listdir(cache)
    except OSError:
        return
    for name in names:
        if name.startswith(_STAMP_PREFIX) and name != stamp:
            _unlink_regular(os.path.join(cache, name))


def _listed_cache_tags(cache: str) -> list[str] | None:
    """:func:`_tag_dirs` of *cache* when *cache* itself is a real directory, else None.

    A cache directory that is a link is never pruned (logged once per process).
    """
    global _linked_cache_logged
    try:
        if platform_compat.is_link_or_junction(cache):
            if not _linked_cache_logged:
                _linked_cache_logged = True
                logger.info("node compile cache: %s is a link, not pruning it", cache)
            return None
        if not stat.S_ISDIR(os.lstat(cache).st_mode):
            return None
    except OSError:
        return None
    return _tag_dirs(cache)


def _prune_cache(cache: str, names: tuple[str, ...], stamp: str) -> None:
    """Remove the tag directories *names* from *cache* and, first, the other builds' stamps.

    Runs on its own thread with every input by value. Each name is checked as a
    real directory (not a link or junction) right before it is removed. The other
    stamps go first, so a thread stopped mid-delete never leaves an old stamp
    beside a half-deleted tag. Every error is logged and skipped. Never raises.
    """
    global _prune_running
    try:
        doomed = [name for name in names if _is_real_dir(cache, name)]
        if not doomed:
            return
        _unlink_other_stamps(cache, stamp)
        for name in doomed:
            if not _is_real_dir(cache, name):
                continue
            try:
                shutil.rmtree(os.path.join(cache, name))
            except OSError:  # a child re-created it mid-delete, or a file is held open
                logger.info("node compile cache: could not remove %s", name, exc_info=True)
            else:
                logger.info("node compile cache: removed the tag %s of another Node", name)
    except Exception:
        logger.debug("node compile cache: prune failed", exc_info=True)
    finally:
        with _prewarm_lock:
            _prune_running = False


def _remove_unused_entries(cache: str) -> None:
    """Remove each entry of *cache* not read or written for :data:`_UNUSED_ENTRY_SECS`.

    Last use is the later of an entry's access and modification times: Node reads an
    entry at every use, so where the filesystem records reads, an entry in use
    stays. Only regular files (by ``lstat``) inside real tag directories go; the
    tag directories stay, since Node makes one when it starts and fills it only
    when it exits. Never raises.
    """
    cutoff = time.time() - _UNUSED_ENTRY_SECS
    for name in _listed_cache_tags(cache) or ():
        tag = os.path.join(cache, name)
        try:
            entries = os.listdir(tag)
        except OSError:
            continue
        for entry in entries:
            path = os.path.join(tag, entry)
            try:
                st = os.lstat(path)
            except OSError:
                continue
            if stat.S_ISREG(st.st_mode) and max(st.st_atime, st.st_mtime) < cutoff:
                _unlink_regular(path)


def _prune_unused(cache: str) -> None:
    """:func:`_remove_unused_entries` on the prune thread, then let the next prune start."""
    global _prune_running
    try:
        _remove_unused_entries(cache)
    except Exception:
        logger.debug("node compile cache: unused-entry prune failed", exc_info=True)
    finally:
        with _prewarm_lock:
            _prune_running = False


def _start_prune(target: Callable[..., None], args: tuple) -> None:
    """Start *target* (*args* by value) on a daemon thread, one prune at a time. Never raises."""
    global _prune_running
    with _prewarm_lock:
        if _prune_running:
            return
        _prune_running = True
    try:
        threading.Thread(
            target=target,
            args=args,
            name=PREWARM_THREAD_NAME,
            daemon=True,
        ).start()
    except Exception:  # a thread that cannot start must not fail the spawn
        logger.debug("node compile cache: prune thread did not start", exc_info=True)
        with _prewarm_lock:
            _prune_running = False


def ensure_engine_bundle_cache(argv: list[str], *, node_version: str = "") -> None:
    """Prune other Node versions' tags and prewarm the engine build in the background.

    *node_version* is the engine's Node version without the ``v`` (``""`` when
    unknown). With it, every tag directory of another Node version is removed on
    a background thread, and the build counts as prewarmed only when its stamp
    and a tag of that version are both there; a stamp without one is removed so
    the build is prewarmed again. A prewarm starts at most once per build per
    gateway process until one succeeds. The session that triggers it starts
    without a cache; later ones read it. The home and the cache directory are
    resolved here, on the caller's thread, and the worker runs through
    ``config.paths.run_with_data_home`` with that home. Never raises.
    """
    try:
        from kiro_crew.config.paths import data_home, run_with_data_home

        stamp = _stamp_name(argv)
        home = data_home()
        cache = node_compile_cache_dir(ROUTE_ENGINE_BUNDLE)
        stamp_path = os.path.join(cache, stamp)
        tags = _listed_cache_tags(cache) if node_version else None
        if tags is not None:
            stale = [tag for tag in tags if not tag.startswith(f"v{node_version}-")]
            if stale:
                _start_prune(_prune_cache, (cache, tuple(stale), stamp))
            if not _has_own_tag(tags, node_version):
                _unlink_regular(stamp_path)
        if os.path.exists(stamp_path):
            return
    except Exception:
        logger.debug("node compile cache: prewarm check failed", exc_info=True)
        return
    with _prewarm_lock:
        if stamp in _prewarm_started:
            return
        _prewarm_started.add(stamp)
    try:
        threading.Thread(
            target=run_with_data_home,
            args=(home, prewarm_engine_bundle_cache, list(argv), cache, node_version),
            name=PREWARM_THREAD_NAME,
            daemon=True,
        ).start()
    except Exception:  # a thread that cannot start must not fail the spawn
        logger.debug("node compile cache: prewarm thread did not start", exc_info=True)
        with _prewarm_lock:
            _prewarm_started.discard(stamp)
