"""Pod runtime core, and the ``kiro_crew.pod.runtime`` compatibility facade.

The core is what every other pod runtime owner builds on, and what repository gates
pin to this file: pod names and errors, the per-pod env file, git worktree
resolution, a pod's identity paths, the ``systemd --user`` adapter with the platform
dispatch in front of launchd and Task Scheduler, the per-name and plane-wide
lifecycle locks, seed sanitization, the pod gateway's environment, and the
owner-only directory helper. Everything that talks to the host lives in the pod
runtime so :mod:`kiro_crew.pod.cli` stays a thin verb layer, and no state is held:
each function reads what it needs from a :class:`PodConfig`.

The other owners import this core. The core imports them in turn only at the end
of its own body, once every name of its own is bound:

* :mod:`kiro_crew.pod.runtime_ports` -- port derivation and allocation
* :mod:`kiro_crew.pod.runtime_attestation` -- who serves a pod's port
* :mod:`kiro_crew.pod.runtime_client` -- health, credential mint, authenticated API
* :mod:`kiro_crew.pod.runtime_home` -- seeding, the OS home, HOME reclamation
* :mod:`kiro_crew.pod.runtime_lifecycle` -- start, stop, backend install
* :mod:`kiro_crew.pod.runtime_boot` -- boot, ``pod exec``, terminal refusals

Every name listed in :data:`_EXPORTS_BY_OWNER` is also reachable here: a read of
``kiro_crew.pod.runtime.<name>`` resolves on the owner, and a write or delete -- a
test's monkeypatch -- is forwarded to it, so the pod CLI, Dev Fleet and the pod
suite keep reaching one namespace. A name an owner adds is reachable here only once
it is listed in that table. A module the pod runtime imports (``time``,
``launchd``, ``pinned_fs``, ...) is one shared object, so patch its attributes
(``rt.time.sleep``). Rebinding the module name is refused, because each importing
module holds its own binding of it. See the facade at the end of this module.
"""

from __future__ import annotations

import codecs
import contextlib
import errno
import importlib
import json
import os
import re
import shutil
import stat
import subprocess
import sys
import threading
import urllib.parse
from dataclasses import dataclass
from pathlib import Path
from time import time_ns
from types import ModuleType
from typing import TYPE_CHECKING, Any

from kiro_crew import pinned_fs, platform_compat
from kiro_crew.atomic_write import atomic_write, retry_read_sharing_window
from kiro_crew.constants import WINDOWS_DEVICE_STEMS
from kiro_crew.dashboard.urls import dashboard_socket_name
from kiro_crew.platform_compat import IS_LINUX, IS_MACOS, IS_WINDOWS, file_lock, open_lock_file
from kiro_crew.pod import detached, env_overrides, launchd
from kiro_crew.pod import provision as prov
from kiro_crew.pod import windows as win_backend
from kiro_crew.pod.config import PodConfig
from kiro_crew.service.common import session_runtime_dir, systemctl_user_env
from kiro_crew.subprocess_utf8 import UTF8_TEXT
from kiro_crew.user_json import strip_utf8_bom

if TYPE_CHECKING:  # served by ``__getattr__`` at runtime; named here for mypy
    from kiro_crew.pod.runtime_attestation import (  # noqa: F401
        OWNER_FOREIGN,
        OWNER_POD,
        OWNER_UNPROVEN,
        attributed_descendants,
        find_port_listeners,
        listening_pid_tool_available,
        loopback_owner_pids,
        port_owner,
        process_start_time,
        run_marker,
    )
    from kiro_crew.pod.runtime_boot import (  # noqa: F401
        EXIT_PROVISIONING,
        EXIT_REFUSED_UNRECOVERABLE,
        TERMINAL_BOOT_EXIT_CODES,
        boot,
        exec_in_pod,
        pod_context,
        refusal_reason,
        require_pod_safe_verb,
        target_supports_flag,
        terminal_exit_code,
    )
    from kiro_crew.pod.runtime_client import (  # noqa: F401
        API_BODY_MAX_BYTES,
        API_METHODS,
        API_READ_METHODS,
        API_TIMEOUT_SECS,
        HEALTH_FOREIGN,
        api_path,
        get_peer_pid,
        health,
        http,
        loopback_urlopen,
        mint_token,
        pod_api,
        published_credential,
        tcp_verified_urlopen,
        unix_socket_urlopen,
    )
    from kiro_crew.pod.runtime_home import (  # noqa: F401
        SeedError,
        atomic_write_at,
        cleanup_home,
        is_link_or_junction,
        is_scenario_ref,
        left_behind_homes,
        orphan_homes,
        pin_directory,
        resolve_seed_scenario,
        resolved_pod_home,
        seed_home_from_scenario,
        seed_mod,
        seeded_scenario_in_home,
        store_mappings,
        write_pod_config,
    )
    from kiro_crew.pod.runtime_lifecycle import (  # noqa: F401
        DRAIN_TIMEOUT_SECS,
        HOME_IN_USE_MARKER,
        RECLAIMED_MARKER,
        cgroup_procs_file,
        drain_cgroup,
        halt_pod,
        install_backend,
        loaded_teardown_hook,
        restart_pod,
        start_pod,
        stop_pod,
        time,
        unit_mod,
    )
    from kiro_crew.pod.runtime_ports import (  # noqa: F401
        AUTO_PORT_KEY,
        allocate_port,
        derive_port,
        operator_pinned,
        socket,
    )

# Pod names become systemd instance names and path segments; keep them strict.
# ``\Z``, not ``$``: ``$`` also matches before a trailing newline.
_NAME_RE = re.compile(r"^[a-zA-Z0-9][a-zA-Z0-9._-]{0,60}\Z")


class PodError(RuntimeError):
    """A pod operation could not be completed (bad name, no worktree, mint failed…)."""


class PodBackendAbsent(PodError):
    """The pod service manager is provably not running on this host.

    Raised only when no user-bus address exists or a completed systemctl probe
    reports no user session. An executable, timeout, or other operational
    failure remains :class:`PodError`, so callers never infer that no live pod
    can exist from a probe they could not run.
    """


class PodOwnershipUnproven(PodError):
    """Ownership could not be PROVEN either way, so a credential was withheld.

    A distinct type because the two refusals want different handling. A
    :data:`OWNER_FOREIGN` verdict is positive knowledge that the port belongs to
    somebody else, and every caller should stop. "Could not prove it" is not that
    — the pod may well be serving — so a caller whose main job is something other
    than the credential (``pod up``, which has already booted the pod) can go on
    and report what it does know, while still never putting the secret on the
    wire. ``pod token`` has nothing else to do and still fails.
    """


def validate_name(name: str) -> str:
    if not name or not _NAME_RE.match(name):
        raise PodError(f"invalid pod name {name!r}")
    return name


def validate_new_name(name: str) -> str:
    """:func:`validate_name`, plus a Windows device stem refusal, for a verb creating a pod.

    ``nul`` or ``con.x`` can be no home, env file or ``feat/<name>`` ref on Windows. Verbs
    on an existing pod keep :func:`validate_name`, so one made before stays stoppable.
    """
    validate_name(name)
    if name.split(".", 1)[0].lower() in WINDOWS_DEVICE_STEMS:
        raise PodError(f"invalid pod name {name!r}")
    return name


# Per-pod env file (pinned CHECKOUT= / PORT= / SEED= / APPROVAL= / CRONS= /
# EMBEDDINGS=). Values are single-quoted on write and unquoted on read; unknown
# keys are preserved on merge.

# Approval modes a pod's gateway may boot with, mirroring the choices on
# ``kirocrew gateway --approval``. This tuple is the ENFORCEMENT point: the env
# file is hand-editable, so ``boot`` re-validates against it instead of trusting
# whatever ``pod up`` wrote. The top-level ``cli_parser_admin.py`` repeats the literal for its
# argparse ``choices`` because that parser deliberately imports no pod module at
# startup; argparse is the UX layer, this tuple is the invariant.
APPROVAL_MODES: tuple[str, ...] = ("reads", "yolo", "interactive")


# Truthy spellings accepted for the boolean ``CRONS=`` key. ``pod up --crons``
# writes ``"1"``; the others are accepted because the env file is hand-editable
# and these are the obvious alternatives. Anything else is treated as OFF, which
# is the pre-existing ``--no-crons`` behavior and the safer of the two.
CRONS_TRUE: frozenset[str] = frozenset({"1", "true", "yes", "on"})


# Falsy spellings accepted for the ``EMBEDDINGS=`` key. Note the inverted
# polarity against ``CRONS``: embeddings are ON for every pod that says nothing,
# so this key exists to express the OFF request and an unrecognised value leaves
# them ON -- the default, hence the safer answer, by the
# same reasoning ``CRONS`` uses for its own default. ``pod up --no-embeddings``
# writes ``"0"``; the rest are accepted because the file is hand-editable.
EMBEDDINGS_FALSE: frozenset[str] = frozenset({"0", "false", "no", "off"})


#: The env var that turns the embedding-model download off, restated here rather
#: than imported because this module runs on the gateway boot path and
#: :mod:`kiro_crew.embeddings` carries the vendored llama.cpp resolution with it --
#: the same boot-path reasoning :mod:`kiro_crew.pod.runtime_home` records for the
#: MCP OAuth grant names.
#: ``test_the_skip_download_env_name_matches_the_embedder`` pins it equal to the
#: embedder's own constant, so the two cannot drift.
SKIP_MODEL_DOWNLOAD_ENV = "KIROCREW_SKIP_MODEL_DOWNLOAD"


#: The embedder's two model-override variables, restated for the same reason
#: and pinned to its constants by
#: ``test_the_embed_model_override_env_names_match_the_embedder``.
#: :func:`build_pod_env` drops both alongside the skip switch: that switch gates
#: only the DOWNLOAD, and :func:`kiro_crew.embeddings.resolve_custom_model` reads
#: ``KIROCREW_EMBED_MODEL_PATH`` first -- so without this a pod booted without
#: embeddings loads the operator's custom GGUF and embeds anyway.
EMBED_MODEL_OVERRIDE_ENVS: tuple[str, ...] = (
    "KIROCREW_EMBED_MODEL_PATH",
    "KIROCREW_EMBED_MODEL_URL",
)


def embeddings_disabled(env_data: dict[str, str]) -> bool:
    """Does this pod's env file ask to boot WITHOUT the embedding model?

    Takes the already-parsed mapping rather than the pod name so the two
    application points -- the gateway's own boot and every ``pod exec``, which
    reaches the env through :func:`pod_context` -- share
    one parsing rule and cannot drift into disagreeing about the same file. Both
    already read that file for ``CHECKOUT``, so this adds no second read.
    """
    return env_data.get("EMBEDDINGS", "").strip().lower() in EMBEDDINGS_FALSE


def _parse_env_text(text: str) -> dict[str, str]:
    """Parse ``KEY='value'`` lines. Split out so a caller that must open the file
    itself -- see ``runtime_ports._read_peer_env``, which needs no-follow semantics -- can
    reuse this exact grammar instead of carrying a second copy that would drift.

    A leading UTF-8 byte-order mark is dropped here, not only in the decode, so a
    caller that decodes the bytes itself still reads the first key without it."""
    out: dict[str, str] = {}
    for ln in strip_utf8_bom(text).splitlines():
        ln = ln.strip()
        if not ln or ln.startswith("#") or "=" not in ln:
            continue
        key, val = ln.split("=", 1)
        raw = val.strip()
        # Strip a single matched surrounding quote pair only (the form
        # write_env_file emits), so a value that legitimately contains a quote is
        # not mangled.
        if len(raw) >= 2 and raw[0] == raw[-1] and raw[0] in "\"'":
            raw = raw[1:-1]
        out[key.strip()] = raw
    return out


def read_env_file(cfg: PodConfig, name: str) -> dict[str, str]:
    """Parsed ``KEY='value'`` pairs for pod *name*, ``{}`` on any ``OSError``.

    Fail-OPEN by design, which bounds who may use it: a missing pod, an
    unreadable pods dir and a comments-only file all yield the same empty
    mapping, so a caller that must tell "absent" from "exists but cannot be
    positively read" MUST NOT read the pin through here -- see
    Dev Fleet's ``_read_pin_strict``, which propagates the failure instead.

    Takes the pod NAME, so the path read is one an operator named. A caller that
    instead reads whatever files happen to be in the pods directory is choosing its
    paths from directory contents rather than from an operator, which is a different
    trust posture -- ``runtime_ports._read_peer_env`` is that caller and does not
    come through here.

    Decoded through the data home's ``.env`` decoder, so a file a Windows editor
    saved as UTF-8 with a byte-order mark reads as UTF-8 with the mark dropped. A
    file without a mark reads as UTF-8 when its bytes are valid UTF-8, whatever
    the locale, so what :func:`write_env_file` stores reads back unchanged; other
    bytes decode with the locale default. A UTF-16 or UTF-32 file raises :class:`PodError` naming the file and the fix:
    reading it as ``{}`` would launch the pod without the operator's variables,
    and :func:`write_env_file` would then overwrite the file it could not read.
    """
    path = cfg.env_file(name)
    try:
        raw = path.read_bytes()
    except OSError:
        return {}
    return _decode_env_file(path, raw)


def _read_env_file_no_follow(path: Path) -> bytes:
    """The env file's bytes, opened with the link at its name refused (``OSError``)."""
    # links_only: a Windows reparse tag that holds the file's own data (a cloud-files
    # placeholder) still opens, as in runtime_ports._read_peer_env.
    fd = platform_compat.open_file_no_reparse(path, links_only=True)
    with os.fdopen(fd, "rb") as fh:
        return fh.read()


def _read_env_bytes_for_write(path: Path) -> bytes | None:
    """The env file's bytes, ``None`` when it does not exist, else :class:`PodError`.

    The base of a merge-write must be the file's real contents: merging onto the
    ``{}`` that :func:`read_env_file` answers for an unreadable file would publish
    only the update and drop ``CHECKOUT``, ``PORT``, ``SEED`` and ``APPROVAL``,
    and a dropped ``APPROVAL`` lands the next boot on auto-approve. So the read
    rides out a Windows sharing hold (:func:`retry_read_sharing_window`), and any
    other failure than a missing file is refused before anything is written.

    The pods directory is agent-writable and this runs outside the sandbox, so a
    ``<name>.env`` swapped for a link to a credential file would be parsed here and
    published by :func:`write_env_file` as a regular file there. The open refuses
    the link in the same call; the settled name then gets the seed reader's gate
    (:func:`sanitized_seed_config`), so one resolving into a protected place is refused.
    """
    try:
        raw: bytes | None = retry_read_sharing_window(lambda: _read_env_file_no_follow(path), path)
    except FileNotFoundError:
        raw = None
    except OSError as exc:
        # ELOOP is the no-follow refusal on Linux, macOS and Windows; EMLINK on FreeBSD.
        if exc.errno in (errno.ELOOP, getattr(errno, "EMLINK", errno.ELOOP)):
            raise PodError(
                f"pod env file {path} is a link, which is never followed; it was left "
                "unchanged. Replace it with a regular file and run the command again"
            ) from exc
        raise PodError(
            f"pod env file {path} cannot be read ({exc.strerror or exc}); "
            "it was left unchanged, run the command again"
        ) from exc
    from kiro_crew.security import is_sensitive_path

    if is_sensitive_path(os.path.realpath(path)):
        raise PodError(
            f"pod env file {path} resolves into a protected location, or its location "
            "could not be checked; it was left unchanged"
        )
    return raw


def _decode_env_file(path: Path, raw: bytes) -> dict[str, str]:
    """Decode and parse env-file *raw* bytes read from *path* (see :func:`read_env_file`)."""
    # Imported here: the config loader is a heavy import the pod CLI does not
    # otherwise need at module load.
    from kiro_crew.config.loader import EnvFileWideEncodingError, decode_env_bytes

    try:
        # The product writes this file as UTF-8, so a file without a mark is
        # read as UTF-8 first; only bytes that are not valid UTF-8 (a file saved
        # by hand in a legacy code page) fall back to the locale default.
        text = decode_env_bytes(raw, "utf-8")
    except EnvFileWideEncodingError as exc:
        raise PodError(
            f"pod env file {path} is saved with a {exc.reason}; save it as UTF-8"
        ) from exc
    except UnicodeDecodeError:
        # Name the ANSI code page explicitly rather than letting
        # decode_env_bytes fall to locale.getpreferredencoding: the gateway
        # launches its children under UTF-8 mode (PYTHONUTF8=1), in which
        # getpreferredencoding answers "utf-8", so the bare fallback would re-run
        # the UTF-8 decode that just failed. locale.getencoding (3.11+) ignores
        # UTF-8 mode and returns the real code page the pod's own boot reads such
        # a file with. A file neither decoder can read raises PodError naming the
        # file, like the wide-encoding arm above, instead of a bare
        # UnicodeDecodeError with no handler.
        import locale

        try:
            text = decode_env_bytes(raw, locale.getencoding())
        except UnicodeDecodeError as exc:
            raise PodError(
                f"pod env file {path} is not valid UTF-8 or {locale.getencoding()} "
                f"({exc.reason}); save it as UTF-8"
            ) from exc
    return _parse_env_text(text)


def check_env_file_writable(cfg: PodConfig, name: str) -> None:
    """Raise :class:`PodError` when :func:`write_env_file` would refuse the file as it is
    now (a link, or one that cannot be read), so a caller can refuse before it acts."""
    _read_env_bytes_for_write(cfg.env_file(name))


def write_env_file(cfg: PodConfig, name: str, updates: dict[str, str]) -> None:
    """Merge *updates* into the pod's env file, preserving existing keys.

    Values MUST be NUL-free and single-line under ``str.splitlines()``: the
    ``KEY='value'`` format does not escape line boundaries. ``--seed`` is
    user-supplied, so reject an invalid value loudly (fail-closed) rather
    than silently writing an un-parseable file.

    **Written atomically**, because readers are deliberately lock-free: ``boot``
    reads this file without taking the mutex (so ``pod up`` can hold it across
    the health wait without deadlocking against the process it waits for). An
    in-place truncating rewrite therefore has a window where a reader — a
    ``Restart=`` re-exec, say — sees a partial or empty file. A dropped
    ``APPROVAL`` is not a benign default: ``boot`` leaves ``approval_mode``
    unset, which falls through to ``cfg.agent.approval_mode`` and lands on
    auto-approve, the LEAST restrictive outcome. Temp-file + rename means an
    unlocked reader sees either the old file or the new one, never a torn one.

    The merge additionally re-acquires :func:`pod_name_mutex`, which every
    mutating pod path already holds at its call site. That is defense in depth
    for direct callers rather than a fix for a live race, and it mirrors what
    ``start_pod`` / ``stop_pod`` already do; reentrancy is what makes
    re-acquiring it inside an outer transaction safe. The file is read once, never
    through a link (:func:`_read_env_bytes_for_write`), and the byte-order mark kept
    comes from those bytes.
    """
    for key, val in updates.items():
        if not env_overrides.is_single_line_env_value(val):
            raise PodError(f"pod env value for {key!r} must be single-line")
    with pod_name_mutex(cfg, name):
        path = cfg.env_file(name)
        raw = _read_env_bytes_for_write(path)
        data = {} if raw is None else _decode_env_file(path, raw)
        data.update(updates)
        for key, val in data.items():
            if not env_overrides.is_single_line_env_value(val):
                raise PodError(f"pod env value for {key!r} must be single-line")
        cfg.make_owner_only_pods_dir()
        # Keep a UTF-8 byte-order mark the file was saved with: it is what makes
        # read_env_file decode the file as UTF-8, and dropping it would leave a
        # non-ASCII value to the locale decode on the next read. Read off the base's
        # bytes: reopening the name could reach a file that read never saw.
        bom = "\ufeff" if raw is not None and raw.startswith(codecs.BOM_UTF8) else ""
        body = bom + "".join(f"{k}='{v}'\n" for k, v in data.items())
        atomic_write(path, body, newline="")


def pin_checkout(cfg: PodConfig, name: str, checkout: Path) -> None:
    """Pin the resolved absolute checkout so the systemd-booted gateway (and any
    ``Restart=`` re-exec) resolves it without shelling git from a clean env."""
    write_env_file(cfg, name, {"CHECKOUT": str(checkout)})


# Git-native worktree resolution. A friendly name maps to an absolute checkout
# via the pinned CHECKOUT=, else `git worktree list`, else an optional root.
def _git_worktrees(ref: Path) -> dict[str, Path]:
    """Map ``{basename | branch | abspath -> checkout}`` for every linked worktree
    of the repo *ref* belongs to. Empty on any git error (not a repo / git absent).
    ``git worktree list`` from ANY linked worktree lists them all.
    """
    try:
        cp = subprocess.run(
            ["git", "-C", str(ref), "worktree", "list", "--porcelain"],
            capture_output=True,
            timeout=10,
            **UTF8_TEXT,
        )
    except (OSError, subprocess.SubprocessError):
        return {}
    if cp.returncode != 0:
        return {}
    out: dict[str, Path] = {}
    cur: Path | None = None
    for ln in cp.stdout.splitlines():
        if ln.startswith("worktree "):
            cur = Path(ln[len("worktree ") :].strip())
            out.setdefault(cur.name, cur)
            out.setdefault(str(cur), cur)
        elif ln.startswith("branch ") and cur is not None:
            br = ln[len("branch ") :].strip()
            if br.startswith("refs/heads/"):
                br = br[len("refs/heads/") :]
            out.setdefault(br, cur)
    return out


def resolve_checkout(
    cfg: PodConfig, name: str, *, cwd: Path | None = None, use_pin: bool = True
) -> Path:
    """Resolve a friendly worktree *name* to an absolute checkout path.

    Order: pinned ``CHECKOUT=`` (if the dir still exists) → ``git worktree list``
    (from ``KIROCREW_POD_REPO`` else *cwd*), matching a worktree's basename, then
    its branch (``name`` or ``feat/<name>``), then an exact path → optional
    ``KIROCREW_POD_WORKTREES_ROOT/name`` fallback → :class:`PodError`.
    """
    # 1. Pinned checkout (authoritative; the path boot() relies on).
    if use_pin:
        pinned = read_env_file(cfg, name).get("CHECKOUT")
        if pinned:
            p = Path(pinned).expanduser()
            if p.is_dir():
                return p

    # 2. Ask git. `ref` is the repo hint or the invoking working directory.
    ref = cfg.repo_hint or (cwd or Path.cwd())
    wts = _git_worktrees(ref)
    # Basename first, as documented: the map shares one key space between
    # basenames and branches in listing order, so an earlier worktree whose
    # BRANCH is *name* would otherwise beat the worktree folder named *name*.
    # A registration whose folder is gone (deleted, not yet pruned) or cannot be
    # read is no basename match (os.path.isdir answers False, never raises); the
    # branch lookups below still see the map as main built it.
    hit = next((p for p in wts.values() if p.name == name and os.path.isdir(p)), None)
    hit = hit or wts.get(name) or wts.get(f"feat/{name}")
    if hit is not None:
        return hit

    # 3. Optional fixed-root fallback (hermetic test/CI planes; no git needed).
    if cfg.worktrees_root is not None:
        cand = cfg.worktrees_root / name
        if cand.is_dir():
            return cand

    raise PodError(
        f"no git worktree {name!r}. Create one for your branch:\n"
        f"  git worktree add ../{name} -b feat/{name} main\n"
        f"  (run `kirocrew pod up {name}` from inside a kirocrew checkout, "
        f"or set KIROCREW_POD_REPO to point at one)"
    )


def pod_unit(cfg: PodConfig, name: str) -> str:
    """systemd unit name for pod *name*."""
    return f"{cfg.unit_prefix}@{name}.service"


def pod_home(cfg: PodConfig, name: str) -> Path:
    return cfg.home_dir(name)


def pod_socket_path(cfg: PodConfig, name: str, port: int) -> Path:
    """Path of pod *name*'s private dashboard unix socket.

    The pod's gateway binds ``dashboard_socket_path(port)`` resolved against ITS
    ``KIROCREW_HOME``, which is :func:`pod_home` -- so the socket lands in the
    pod's isolated home, not in the host's data home. Calling
    ``dashboard_socket_path`` from here would resolve THIS process's home and
    name a socket the pod never binds, which is why only the file name comes from
    the shared definition and the directory comes from the pod.

    That directory is the security property: it is created owner-only
    (``make_owner_only_dir``) and the socket is ``chmod 0600``, so no other local
    user can answer here -- unlike the pod's TCP port, which any local user can
    bind once the pod releases it.
    """
    return pod_home(cfg, name) / dashboard_socket_name(port)


# systemd --user helpers.
# The runtime-dir and bus-pointer resolution is shared with the service module's
# user-scope verbs (`kiro_crew.service.common`): both spawn `systemctl --user`
# and both read a bus failure as a verdict about the host, so one resolver
# decides what environment such a spawn sees. Kept under the module-level names
# `pod/cli.py` and the tests reach for.
_session_runtime_dir = session_runtime_dir


def _address_socket_paths(address: str) -> list[str] | None:
    """Filesystem socket paths named by a D-Bus address, or ``None``.

    A D-Bus address is a semicolon-separated list of ``transport:key=value``
    entries whose values are percent-escaped. ``unix:path=`` is the only form
    that names something on the filesystem to check: ``unix:abstract=`` lives in
    the abstract namespace, and ``tcp:``/``unixexec:``/``autolaunch:`` are not
    filesystem objects at all. ``None`` means at least one entry cannot be
    checked, so the address as a whole carries no filesystem verdict.
    """
    entries = [entry for entry in address.split(";") if entry.strip()]
    if not entries:
        return None
    paths: list[str] = []
    for entry in entries:
        transport, _, arguments = entry.partition(":")
        if transport.strip() != "unix":
            return None
        path = None
        for pair in arguments.split(","):
            key, separator, value = pair.partition("=")
            if separator and key.strip() == "path":
                path = urllib.parse.unquote(value.strip())
                break
        if not path:
            return None
        paths.append(path)
    return paths


def session_bus_socket() -> str:
    """Path of the D-Bus socket that fronts this user's systemd instance.

    An explicitly-set ``DBUS_SESSION_BUS_ADDRESS`` that names a filesystem
    socket wins, so a refusal names the path it actually judged rather than a
    conventional one the caller never pointed at.
    """
    address = os.environ.get("DBUS_SESSION_BUS_ADDRESS")
    if address:
        paths = _address_socket_paths(address)
        if paths:
            return paths[0]
    return os.path.join(_session_runtime_dir(), "bus")


def has_session_bus() -> bool:
    """Whether a systemd user-bus address is available to probe.

    An explicitly-set ``DBUS_SESSION_BUS_ADDRESS`` is taken at face value because
    it may name a non-filesystem transport. Otherwise the conventional socket
    must exist. This is only the cheap availability hint; :func:`probe_user_bus`
    makes the authoritative connection attempt.

    Face value is deliberate and load-bearing beyond diagnosis: a stale explicit
    address must never be reported as a provably absent backend, because that is
    what authorizes destructive Dev Fleet worktree removal. Naming the stale case
    is :func:`user_bus_failure_message`'s job, and it keeps the operational
    classification untouched.
    """
    if os.environ.get("DBUS_SESSION_BUS_ADDRESS"):
        return True
    return os.path.exists(session_bus_socket())


USER_BUS_REACHABLE = "reachable"


USER_BUS_NO_SESSION = "no_session"


USER_BUS_SANDBOXED_AWAY = "sandboxed_away"


USER_BUS_ERROR = "error"


_USER_BUS_PROBE_TIMEOUT_SECONDS = 5


@dataclass(frozen=True)
class UserBusProbe:
    """One ``systemctl --user is-system-running`` reachability verdict."""

    status: str
    socket: str
    detail: str


# systemd's load path for SYSTEM units, highest precedence first: Table 1 ("Load
# path when running in system mode") of systemd.unit(5), checked against the
# systemd 261 manual. `user@.service` is a system unit PID 1 instantiates per uid,
# so the system table is the right one.
#
# The list is the COMPLETE table: a short search path is a false "absent", and the
# caller would then name a platform limit instead of telling the reader to start
# the manager. `/lib/systemd/system` is the pre-usr-merge location of
# `/usr/lib/systemd/system`, kept for split-usr hosts. Order decides only which
# path a message names; presence is "any one of these exists".
#
# Only the fallback for when the system manager cannot be asked (see
# `user_manager_unit`): this walk reads a MASKED template as present and does
# not see `$SYSTEMD_UNIT_PATH`.
_SYSTEMD_SYSTEM_UNIT_DIRS = (
    "/etc/systemd/system.control",
    "/run/systemd/system.control",
    "/run/systemd/transient",
    "/run/systemd/generator.early",
    "/etc/systemd/system",
    "/etc/systemd/system.attached",
    "/run/systemd/system",
    "/run/systemd/system.attached",
    "/run/systemd/generator",
    "/usr/local/lib/systemd/system",
    "/usr/lib/systemd/system",
    "/lib/systemd/system",
    "/run/systemd/generator.late",
)

# Both shapes of per-user manager unit (the `user@.service` template and a
# hand-installed `user@<uid>.service`) are looked up through `_unit_paths` over
# the single `_SYSTEMD_SYSTEM_UNIT_DIRS` list above, never a second tuple, so the
# two searches cannot cover different directories.
_USER_MANAGER_TEMPLATE_NAME = "user@.service"


def _unit_paths(name: str) -> tuple[str, ...]:
    """Candidate paths for a unit ``name``, in systemd precedence order."""
    return tuple(f"{directory}/{name}" for directory in _SYSTEMD_SYSTEM_UNIT_DIRS)


def _user_manager_template() -> str | None:
    """Path of systemd's per-user manager template, or ``None`` when absent.

    Only the TEMPLATE. A host without it can still have a per-user manager, via a
    hand-installed ``user@<uid>.service``, so absence here is not the answer to
    "can this host run pods" -- :func:`user_manager_unit` is, and it checks both
    shapes. Enterprise Linux 7 derivatives (RHEL 7, CentOS 7, Amazon Linux 2) are
    the case that matters: they carry systemd 219 with the per-user manager left
    out, so neither shape is present and ``loginctl enable-linger`` has nothing to
    start.

    Probed by unit path, the fallback for when the system manager cannot be
    asked. Deliberately NOT keyed on the bus socket: a stray session
    ``dbus-daemon`` can create the socket on a host with no per-user manager,
    which makes the socket a false positive for "pods can run".
    """
    for path in _unit_paths(_USER_MANAGER_TEMPLATE_NAME):
        if os.path.exists(path):
            return path
    return None


def _system_load_state(unit: str) -> str | None:
    """``LoadState`` the SYSTEM manager reports for ``unit``; ``None`` if it cannot say.

    System scope needs no user bus. PID 1 resolves the name as it would to start
    it: a concrete unit file before its template, masks, its own unit path.
    """
    systemctl_bin = platform_compat.trusted_system_bin("systemctl")
    if systemctl_bin is None:
        return None
    try:
        cp = _run(
            [systemctl_bin, "show", "--property=LoadState", unit],
            timeout=_USER_BUS_PROBE_TIMEOUT_SECONDS,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    key, _, state = cp.stdout.strip().partition("=")
    if cp.returncode != 0 or key != "LoadState" or not state:
        return None
    return state


def user_manager_unit(uid: int) -> str | None:
    """Name or path of a per-user manager unit this host could start, or ``None``.

    Wider than :func:`_user_manager_template` on purpose, and it is this — not the
    template alone — that answers "can this host have a ``systemd --user``
    instance". Two shapes count:

    * the template ``user@.service``, which logind instantiates per uid; and
    * a concrete ``user@<uid>.service`` installed directly.

    The second is not hypothetical: ``docs/guides/remote-and-mobile.md`` tells
    the reader to write ``/etc/systemd/system/user@$(id -u).service`` by hand and
    enable it, which is the documented way to get a per-user manager on a host
    whose distribution ships no template. systemd loads that concrete unit
    without ever consulting the template, so keying the platform gate on the
    template alone would refuse pods on a host that followed this repo's own
    guide and has a working instance.

    The system manager answers first, so a masked unit counts as absent; the
    unit-path walk runs only when it cannot be asked.
    """
    if uid >= 0:
        unit = f"user@{uid}.service"
        state = _system_load_state(unit)
        if state is not None:
            return None if state in ("not-found", "masked") else unit
    template = _user_manager_template()
    if template is not None:
        return template
    # Callers resolve the uid, so a host without `os.getuid` (Windows) reaches
    # here with -1 rather than a uid this function invented.
    if uid < 0:
        return None
    for path in _unit_paths(f"user@{uid}.service"):
        if os.path.exists(path):
            return path
    return None


def _systemctl_env() -> dict[str, str]:
    """Environment for the pod runtime's ``systemctl --user`` spawns.

    The session-bus backfill is :func:`kiro_crew.service.common.systemctl_user_env`
    (why it exists and what it never overrides is documented there). Pods add one
    thing on top: Kiro Crew's CLI and error classifier use English diagnostics,
    so the service-manager tools are pinned to their stable C messages and a host
    locale cannot turn Permission denied or No medium found into the generic
    failure class.
    """
    env = systemctl_user_env()
    env["LC_ALL"] = "C"
    return env


def _run(cmd: list[str], timeout: int = 15) -> subprocess.CompletedProcess:
    return subprocess.run(
        cmd,
        capture_output=True,
        timeout=timeout,
        env=_systemctl_env(),
        **UTF8_TEXT,
    )


def probe_user_bus() -> UserBusProbe:
    """Classify whether this process can connect to the systemd user bus.

    A socket's existence proves only that a user manager created it. An outer
    sandbox can still deny ``connect(2)``, which is the failure this probe must
    keep distinct from a machine with no user manager at all. A nonzero
    ``is-system-running`` result with a state on stdout is reachable: systemd
    returns nonzero for valid states such as ``degraded``.

    A provably absent address needs no subprocess and is the only source of
    ``USER_BUS_NO_SESSION``. Once a probe is spawned, permission denial is the
    only separately classified failure; every other failure is operationally
    unknown, never proof that no backend exists.
    """
    sock = session_bus_socket()
    if not has_session_bus():
        return UserBusProbe(USER_BUS_NO_SESSION, sock, "")

    systemctl_bin = platform_compat.trusted_system_bin("systemctl")
    if systemctl_bin is None:
        return UserBusProbe(
            USER_BUS_ERROR,
            sock,
            "systemctl was not found in trusted system directories",
        )

    try:
        cp = _run(
            [systemctl_bin, "--user", "is-system-running"],
            timeout=_USER_BUS_PROBE_TIMEOUT_SECONDS,
        )
    except subprocess.TimeoutExpired as exc:
        return UserBusProbe(
            USER_BUS_ERROR,
            sock,
            f"systemctl --user is-system-running timed out after {exc.timeout}s",
        )
    except OSError as exc:
        return UserBusProbe(USER_BUS_ERROR, sock, str(exc))

    stdout = (cp.stdout or "").strip()
    detail = (cp.stderr or cp.stdout or "").strip()
    lowered = detail.casefold()
    if "permission denied" in lowered or "eacces" in lowered:
        return UserBusProbe(USER_BUS_SANDBOXED_AWAY, sock, detail)
    if cp.returncode == 0 or stdout:
        return UserBusProbe(USER_BUS_REACHABLE, sock, detail)
    if not detail:
        detail = f"systemctl --user is-system-running exited {cp.returncode} without output"
    return UserBusProbe(USER_BUS_ERROR, sock, detail)


#: The next step for an agent session, whose sandboxed shell is the usual caller
#: that a pod command refuses. The Dev Fleet pod tools run in the gateway, which
#: holds the host bus and mints the pod token itself. A session lists its tools
#: when it starts, so one already open when the app is enabled does not get them.
#: shortcut: names only the tools the adoption-pinned Dev Fleet release declares,
#: name the newer pod tools here once the app repo ships them and the pin is bumped.
AGENT_POD_TOOLS_HINT = (
    "From an agent session, use the pod_up tool instead (pod_status, pod_restart "
    "and pod_down too). They need the Dev Fleet app turned on in Apps, and they "
    "appear only in a chat started after it is turned on."
)


def _no_user_manager_remedy() -> str:
    """The remedy for a host with no per-user systemd instance running.

    ``loginctl`` talks to the SYSTEM bus, so it is not self-service on a host
    that cannot reach a bus at all, and ``sudo loginctl enable-linger <name>``
    still fails where root's name lookup does not resolve the account. Naming the
    privileged uid form and a preview path that needs no systemd leaves an actor
    who can act in every case.
    """
    uid = getattr(os, "getuid", lambda: -1)()
    user = os.environ.get("USER") or os.environ.get("LOGNAME") or str(uid)
    return (
        f"Fix: loginctl enable-linger {user}\n"
        "If that command itself cannot connect to a bus, this shell cannot reach the "
        "system bus either, so it can never be the remedy from here: run it from a "
        "host shell, or have an administrator run "
        f"`sudo loginctl enable-linger {uid}` — the numeric uid resolves where a "
        "name lookup does not.\n"
        "To preview a worktree with no systemd at all, use `./dev-backend.sh`."
    )


#: The first Dev Fleet release whose pod tools ask to keep the user service manager.
#: An installed copy older than this runs every pod command under the bus mask.
DEV_FLEET_KEEPS_SESSION_SERVICES_SINCE = "1.1.0"


def _in_crew_bus_mask() -> bool:
    """Whether Kiro Crew's own sandbox launcher hid the session services from this process.

    The launcher sets this address (``sandbox_launcher_parts.exec_lockdown``) on every
    spawn not planned with the session services kept, so a pod command that sees it
    was started by a caller that did not ask to keep the user service manager. The
    launcher's ``KIROCREW_SANDBOX_ACTIVE`` marker cannot tell instead: this CLI's entry
    point drops it before a verb runs (``cli.main``).
    """
    return os.environ.get("DBUS_SESSION_BUS_ADDRESS") == "disabled:"


def user_bus_failure_message(result: UserBusProbe) -> str:
    """Render one actionable pod error and retain any systemctl diagnostic."""
    raw = result.detail.strip()
    reason = raw.rsplit(":", 1)[-1].strip() if raw else "probe failed without a diagnostic"
    if _in_crew_bus_mask():
        # The host is fine; the mask is ours. Telling the reader to fix the host sends
        # them after the wrong thing. A Dev Fleet installed before it learned to ask
        # (``keep_session_services``, App Kit level 93) lands here from its pod tools.
        message = (
            f"Cannot reach the systemd user bus at {result.socket} ({reason}). "
            "This command's bus address is `disabled:`: Kiro Crew's sandbox hides the "
            "user service manager from it, because the program that started it did "
            "not ask to keep it.\n"
            + AGENT_POD_TOOLS_HINT
            + "\nIf a pod tool itself gave this answer, the installed Dev Fleet app "
            f"is older than {DEV_FLEET_KEEPS_SESSION_SERVICES_SINCE} and does not ask: "
            "update Dev Fleet in Apps."
        )
    elif result.status == USER_BUS_SANDBOXED_AWAY:
        message = (
            f"Cannot reach the systemd user bus at {result.socket} ({reason}). "
            "An outer layer, such as a container or launcher shim, blocks this "
            "process from reaching the user bus. Run pod commands from a host shell.\n"
            + AGENT_POD_TOOLS_HINT
        )
    elif result.status == USER_BUS_NO_SESSION:
        message = (
            f"Cannot reach the systemd user bus at {result.socket} (no user session bus). "
            "Pods are systemd --user units, so one is required.\n" + _no_user_manager_remedy()
        )
    elif not os.path.exists(result.socket):
        # A probe ran and failed against a path that holds no socket. The class
        # stays operationally unknown — an explicit address is never proof that
        # no backend exists — but the remedy is the one a stopped per-user
        # manager needs, not an instruction to rerun the command that just
        # failed. A login session exports the address and a `Linger=no` manager
        # then stops at logout and deletes the socket, which is the usual state
        # on a Cloud Dev Desktop.
        message = (
            f"Cannot reach the systemd user bus at {result.socket} ({reason}). "
            "Nothing is listening at that path, so the address is stale: a per-user "
            "systemd instance is not running, and pods are systemd --user units.\n"
            + _no_user_manager_remedy()
        )
    else:
        message = (
            f"Cannot reach the systemd user bus at {result.socket} ({reason}). "
            "Run `systemctl --user is-system-running` from a host shell and fix that "
            "error before using pod commands."
        )
    if raw:
        return f"{message}\nRaw systemctl error: {raw}"
    return message


def require_systemd() -> None:
    """Raise :class:`PodError` unless cheap systemd prerequisites exist.

    Pods are Linux ``systemd --user`` only (see ``pod/README.md`` → Platform).
    This gate spawns nothing while a bus address exists, because every systemd
    and journalctl helper calls it. The authoritative connection attempt belongs
    at :func:`require_backend` verb entry and in doctor, not before every unit
    query.

    A missing bus has two causes with different remedies. With a per-user
    manager unit installed, ``enable-linger`` starts the stopped instance.
    Without either a template or a concrete uid unit, there is no manager for
    linger to start: name the platform limit and point at ``dev-backend.sh``.
    Only this branch asks the system manager (:func:`user_manager_unit`), and
    its answer picks the remedy; the refusal is ``PodBackendAbsent`` either way.
    """
    if not IS_LINUX:
        raise PodError(
            f"pods require Linux `systemctl --user`; this host is {sys.platform}. "
            "Use `./dev-backend.sh` to preview a worktree on this platform."
        )
    if shutil.which("systemctl") is None:
        raise PodError("pods require `systemctl --user`, but no `systemctl` was found on PATH.")
    if not has_session_bus():
        uid = getattr(os, "getuid", lambda: -1)()
        if user_manager_unit(uid) is None:
            raise PodBackendAbsent(
                "pods require `systemd --user`, which this host does not provide: no "
                f"per-user manager unit is installed (user@{uid}.service and the "
                f"{_USER_MANAGER_TEMPLATE_NAME} template are absent or masked).\n"
                "Enterprise Linux 7 derivatives (RHEL 7, CentOS 7, Amazon Linux 2) ship "
                "systemd without it, so `loginctl enable-linger` cannot help: there is "
                "no unit for it to start.\n"
                "Use `./dev-backend.sh` to run a worktree gateway on this host."
            )
        raise PodBackendAbsent(
            user_bus_failure_message(UserBusProbe(USER_BUS_NO_SESSION, session_bus_socket(), ""))
        )


def uses_systemd() -> bool:
    """Whether pods here are ``systemd --user`` units: not launchd, Windows or detached."""
    return not (IS_MACOS or IS_WINDOWS or detached.selected())


def _record_backend() -> ModuleType:
    """The backend that keeps its own process record: Task Scheduler, or detached."""
    return win_backend if IS_WINDOWS else detached


def require_backend() -> None:
    """Gate on whatever service manager THIS host uses for pods.

    Linux verb entries pay for one authoritative connection probe. Low-level
    systemctl helpers retain only :func:`require_systemd`'s cheap checks, so one
    verb cannot spawn a fresh five-second probe before every unit query.
    """
    if IS_MACOS:
        try:
            launchd.require_backend()
        except launchd.LaunchdError as exc:  # translate to the pod error type
            raise PodError(str(exc)) from exc
        return
    if IS_WINDOWS:
        try:
            win_backend.require_backend()
        except win_backend.WindowsTaskCreateRefused as exc:
            # The scheduler answered and refused: like systemd with no user
            # session, pods cannot exist here, so callers take the absent path.
            raise PodBackendAbsent(str(exc)) from exc
        except win_backend.WindowsTaskError as exc:  # translate to the pod error type
            raise PodError(str(exc)) from exc
        except subprocess.TimeoutExpired as exc:
            # Not PodBackendAbsent: a scheduler that did not answer is no proof of none.
            raise PodError(
                f"Task Scheduler did not answer within {exc.timeout}s; run "
                "`sc.exe query Schedule` to check the Task Scheduler service"
            ) from exc
        return
    if detached.selected():
        detached.require_backend()
        return

    require_systemd()
    result = probe_user_bus()
    if result.status == USER_BUS_REACHABLE:
        return
    error_type = PodBackendAbsent if result.status == USER_BUS_NO_SESSION else PodError
    raise error_type(user_bus_failure_message(result))


def systemctl(*args: str, timeout: int = 15) -> subprocess.CompletedProcess:
    require_systemd()
    systemctl_bin = platform_compat.trusted_system_bin("systemctl")
    if systemctl_bin is None:
        raise PodError(
            "pods require `systemctl --user`, but no systemctl executable was found "
            "in trusted system directories; refusing to resolve it from PATH."
        )
    try:
        return _run([systemctl_bin, "--user", *args], timeout=timeout)
    except subprocess.TimeoutExpired as exc:
        # Not PodBackendAbsent: a manager that did not answer is no proof of none.
        raise PodError(
            f"`systemctl --user {args[0] if args else ''}` did not answer within "
            f"{exc.timeout}s; run `systemctl --user is-system-running` to see why"
        ) from exc


def is_active(cfg: PodConfig, name: str) -> bool:
    if IS_MACOS:
        try:
            return launchd.is_active(cfg, name)
        except launchd.LaunchdError as exc:
            # Fail closed as the documented pod error, not a traceback: the
            # probe REFUSES to call a pod absent when launchctl cannot answer.
            raise PodError(str(exc)) from exc
    if IS_WINDOWS or detached.selected():
        return _record_backend().is_active(cfg, name)
    cp = systemctl("is-active", "--quiet", pod_unit(cfg, name))
    return cp.returncode == 0


def main_pid(cfg: PodConfig, name: str) -> int | None:
    """PID of the pod's OWN gateway process, or ``None`` when it is not running.

    This is the pod's identity, and it is exact rather than approximate because
    of how a pod boots: the unit is ``Type=simple`` running ``kirocrew pod _run
    %i``, and :func:`_run` finishes with ``os.execve`` of the worktree's
    ``kirocrew gateway``. The gateway therefore REPLACES the unit's main process
    instead of being spawned beneath it, so ``MainPID`` names the very process
    that binds the pod's port — no descendant walk, no cgroup scan.

    Raises :class:`PodError` when the service manager could not be asked at all.
    That is deliberately a different answer from ``None``: "asked, and this pod
    has no process" is a fact a caller can act on (see :func:`port_owner`, where
    it is what lets a listener be attributed to somebody else), while "could not
    ask" must leave the question open. ``systemctl show`` prints ``MainPID=0``
    for a dead or unknown unit and still exits 0, so an output with no
    ``MainPID`` line at all is the honest signal that the query itself failed.

    Windows has no ``exec``, so the gateway there is the wrapper's CHILD rather
    than its replacement; :func:`kiro_crew.pod.windows.supervise_gateway` records
    a pid plus its creation identity that may be the launcher ancestor of the
    process binding the port. :func:`port_owner` accounts for that shape by
    proving ownership through attributed descendants.
    """
    if IS_MACOS:
        return launchd.main_pid(cfg, name)
    if IS_WINDOWS or detached.selected():
        return _record_backend().main_pid(cfg, name)
    cp = systemctl("show", pod_unit(cfg, name), "-p", "MainPID")
    for ln in cp.stdout.splitlines():
        if ln.startswith("MainPID="):
            raw = ln.split("=", 1)[1].strip()
            pid = int(raw) if raw.isdigit() else 0
            return pid if pid > 0 else None
    raise PodError(
        f"could not read MainPID for pod {name!r} from systemctl "
        f"(rc={cp.returncode}): {(cp.stderr or cp.stdout or '').strip()}"
    )


def unit_state(cfg: PodConfig, name: str) -> tuple[str, int]:
    """(ActiveState, NRestarts) for the pod's unit — ("unknown", 0) on error.

    Lets the up-path tell a CRASHED/crash-looping worktree gateway (a broken
    build, import error, bad config) apart from one that is just slow to come up —
    so we fail fast with the gateway's own error instead of polling a dead unit
    for the full timeout.

    On macOS launchd exposes no restart counter; see
    :func:`kiro_crew.pod.launchd.unit_state` for how the crash signal is
    preserved without one. Windows Task Scheduler exposes neither a restart
    counter nor a restart policy, and its status output is localized; see
    :func:`kiro_crew.pod.windows.unit_state` for the two recorded facts the
    same signal is derived from there.
    """
    if IS_MACOS:
        return launchd.unit_state(cfg, name)
    if IS_WINDOWS or detached.selected():
        return _record_backend().unit_state(cfg, name)
    cp = systemctl("show", pod_unit(cfg, name), "-p", "ActiveState", "-p", "NRestarts")
    state, restarts = "unknown", 0
    for ln in cp.stdout.splitlines():
        if ln.startswith("ActiveState="):
            state = ln.split("=", 1)[1].strip()
        elif ln.startswith("NRestarts="):
            val = ln.split("=", 1)[1].strip()
            if val.isdigit():
                restarts = int(val)
    return state, restarts


# journal_mark key for the systemd backend: wall-clock microseconds since the
# epoch, read by recent_journal as journalctl's --since bound.
JOURNAL_SINCE_USEC = "journal_since_usec"


def journal_mark(cfg: PodConfig, name: str) -> dict[str, int]:
    """Mark where the next start's log output begins.

    Every backend keeps earlier starts' output: launchd and the Windows wrapper
    append to the same log files, and the user journal keeps the unit's past
    invocations. Taken just before ``start_pod``, the mark lets
    ``recent_journal(..., since=mark)`` keep an earlier start's lines (an old
    ``FATAL``) out of this start's failure report. The file backends mark byte
    offsets; systemd marks the current time.
    """
    if IS_MACOS:
        return launchd.journal_mark(cfg, name)
    if IS_WINDOWS or detached.selected():
        return _record_backend().journal_mark(cfg, name)
    return {JOURNAL_SINCE_USEC: time_ns() // 1000}


def recent_journal(
    cfg: PodConfig, name: str, lines: int = 30, since: dict[str, int] | None = None
) -> str:
    """Tail the pod's log — surface a boot failure's real cause.

    launchd has no journal, so on macOS this tails the files the pod's plist
    routes stdout/stderr to. Task Scheduler has none either, so on Windows this
    tails the files the generated ``.cmd`` wrapper redirects into. Same
    contract, different mechanism. *since* is a ``journal_mark``: only output
    written after it is returned.
    """
    if IS_MACOS:
        return launchd.recent_journal(cfg, name, lines=lines, since=since)
    if IS_WINDOWS or detached.selected():
        return _record_backend().recent_journal(cfg, name, lines=lines, since=since)
    # journalctl is a sibling of systemctl, not routed through it — gate it too,
    # or this one call still raises a bare FileNotFoundError off-Linux.
    require_systemd()
    bound: list[str] = []
    if since is not None and JOURNAL_SINCE_USEC in since:
        secs, usecs = divmod(since[JOURNAL_SINCE_USEC], 1_000_000)
        bound.append(f"--since=@{secs}.{usecs:06d}")
    unit = pod_unit(cfg, name)
    journalctl_bin = platform_compat.trusted_system_bin("journalctl")
    if journalctl_bin is None:
        return "(could not read the pod journal: no journalctl in the trusted system directories)"
    try:
        # _run decodes as UTF-8: journalctl prints the journal's UTF-8 raw even
        # under the LC_ALL=C it pins, and a boot failure may name a non-ASCII path.
        cp = _run(
            [journalctl_bin, "--user", "-u", unit, "-n", str(lines), "--no-pager", *bound],
            timeout=10,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        # Said, not raised: `pod up` prints this tail and must still stop the unit.
        return f"(could not read the pod journal: {exc})"
    return cp.stdout


def active_names(cfg: PodConfig) -> set[str]:
    """Worktree names with an active pod unit (one cheap call)."""
    if IS_MACOS:
        try:
            return launchd.active_names(cfg)
        except launchd.LaunchdError as exc:
            raise PodError(str(exc)) from exc
    if IS_WINDOWS or detached.selected():
        return _record_backend().active_names(cfg)
    pat = f"{cfg.unit_prefix}@*.service"
    cp = systemctl("list-units", pat, "--state=active", "--no-legend", "--plain", "--no-pager")
    if cp.returncode != 0:
        # A query that failed printed nothing, and nothing is not "no pods": `pod ls`
        # would answer an empty list, and an orphan sweep would judge every live
        # pod's HOME an orphan. An unreachable manager is named the way a verb entry
        # names it; one that answered and still failed gets its own diagnostic.
        require_backend()
        detail = (cp.stderr or cp.stdout or "").strip() or f"exit {cp.returncode}"
        raise PodError(f"`systemctl --user list-units` failed: {detail}")
    rx = re.compile(rf"{re.escape(cfg.unit_prefix)}@(.+)\.service")
    names: set[str] = set()
    for ln in cp.stdout.splitlines():
        parts = ln.split()
        if not parts:
            continue
        m = rx.match(parts[0])
        if m:
            names.add(m.group(1))
    return names


# Lifecycle locks. Every mutating pod path cooperates on these, including the
# per-pod env file writer above and :mod:`kiro_crew.pod.runtime_lifecycle`.
_MUTEX_STATE = threading.local()


@contextlib.contextmanager
def pod_name_mutex(cfg: PodConfig, name: str):
    """Serialize this pod's lifecycle transactions per name, on every platform.

    ``down`` and ``up`` are independent entry points (the CLI, and Dev Fleet which
    shells out to it) with no other per-name coordination. Both platforms reclaim
    the isolated HOME on the ``down`` path, so both have the same race: a
    stop that has just confirmed the service gone races a concurrent start, whose
    checkout pin and service definition the stop's sweep would then delete. An
    exclusive flock on a sibling lock file makes each whole transaction (pin +
    definition + start on the up side; stop + drain + HOME sweep + env unlink on
    the down side) atomic with respect to the same name.

    **Reentrant within a thread** so the CLI can hold it across a transaction
    while :func:`start_pod` / :func:`stop_pod` re-acquire it internally (their own
    protection for direct callers): an advisory lock is per open-file-description,
    so a naive second acquisition in the same thread would deadlock against itself.

    Advisory and cooperative by design: every mutating path routes through here.
    The lock itself goes through :func:`kiro_crew.platform_compat.file_lock`, which
    is `flock` on POSIX and `msvcrt.locking` on Windows, so a pod plane on either
    platform is serialized by the same call. The fd comes from
    :func:`kiro_crew.platform_compat.open_lock_file`, which creates-or-opens
    without truncating: `open(path, "w")` truncates BEFORE any lock is held, and on
    Windows a contender then locks an already-emptied file. `file_lock` fails
    CLOSED, so a stuck holder raises instead of letting a second transaction run
    unserialized. The lock file is deliberately never deleted: unlinking one
    another process may be opening reintroduces the race the lock exists to close.
    """
    held = getattr(_MUTEX_STATE, "held", None)
    if held is None:
        held = _MUTEX_STATE.held = {}
    key = f"{cfg.unit_prefix}@{name}"
    if held.get(key, 0):
        held[key] += 1
        try:
            yield
        finally:
            held[key] -= 1
        return
    cfg.pods_dir.mkdir(parents=True, exist_ok=True)
    lock_file = cfg.pods_dir / f"{key}.lock"
    with open_lock_file(lock_file) as fd:
        with file_lock(fd, exclusive=True):
            held[key] = 1
            try:
                yield
            finally:
                held[key] = 0


#: Reserved "name" the plane-wide lock borrows from :func:`pod_name_mutex`. Safe
#: because ``_NAME_RE`` forbids ``@``, so no real pod can ever produce this key.
_PLANE_LOCK_NAME = "@plane"


@contextlib.contextmanager
def pod_plane_mutex(cfg: PodConfig):
    """Serialize port CLAIMING across the whole pod plane, not just one name.

    :func:`pod_name_mutex` is per name, which is the right grain for the pin +
    definition + start transaction it guards -- two different pods have no reason
    to serialize their lifecycles. Port allocation is the exception: it is the one
    step where two DIFFERENT names contend, because they contend for the band
    rather than for each other's state.

    Without this, two colliding names ``up``'d concurrently (Dev Fleet's normal
    shape) hold disjoint name locks, both probe the same port free, and both boot
    onto it -- exactly the crash-loop :func:`allocate_port` exists to prevent.
    ``apps/backend_runtime/ports.py``'s ``_reserve_free_port`` carries the same lesson one
    subsystem over: "Probing without reserving ... lets two apps be handed the same
    port -- both children then bind it and the loser dies with EADDRINUSE."

    Implemented by BORROWING :func:`pod_name_mutex` under a reserved name rather
    than copying its body: the two differ only in the key, and a second
    hand-maintained copy would drift the moment either grew a feature. The key,
    lock file, reentrancy and lock ordering are therefore identical by
    construction rather than by review.

    **What this does NOT close, stated rather than implied.** The probe releases
    the port before the pod's gateway binds it, and the gateway is a separate
    process, so no lock held here can span the choose->bind gap; a unit is
    ``Type=simple``, so ``start_pod`` returns before the bind. Holding this until a
    health check confirmed the bind WOULD close it, at the cost of serializing
    every pod boot on the plane behind up to 45 health polls of the previous one.
    What closes most of the gap instead is :func:`_walk_band_for_free` consulting
    the pins already recorded on disk, so a concurrent claim is visible before its
    gateway is listening. See that function for the residue that remains.

    Held INSIDE :func:`pod_name_mutex` wherever both are taken, so the acquisition
    order is always name -> plane and cannot deadlock against a second holder.
    """
    with pod_name_mutex(cfg, _PLANE_LOCK_NAME):
        yield


# Seed sanitization — deny-by-default. A seeded pod must NEVER be able to grab a
# live messaging identity, so we only ever return a config with the tunnel and
# every self-activating channel DISABLED. Anything that prevents us from positively
# guaranteeing that (missing file, bad JSON) returns None → the caller skips the
# seed and the pod boots blank.

# Config sections a sanitized seed boots with ``enabled=False``. Deny-by-default:
# every channel carrying a config-level ``enabled`` is listed, because that flag is
# the only thing between a seed cloned from the real config (the intended
# ``--seed ~/.kiro/crew`` workflow) and a pod that answers real people as the
# operator's bot. The channel's credential is not a second gate — Telegram,
# Discord, Webex and Weixin read their token straight out of the seeded
# config.json; iMessage needs no credential at all, since its transport is the
# operator's own signed-in Messages.app; and Teams keeps its App ID in config.json
# while ``MICROSOFT_APP_PASSWORD`` reaches the pod through the inherited env.
# Slack is deliberately absent: it has no config-level enable, being gated purely
# on credentials that ``build_pod_env`` scrubs.
#
# ``test_pod_env.py::TestSeedSanitization`` pins this tuple against
# ``channels.builtin_channel_descriptors()``
# so a channel added to the roster cannot reach a pod ungated.
SEED_DISABLED_SECTIONS: tuple[str, ...] = (
    "tunnel",
    "wecom",
    "telegram",
    "discord",
    "webex",
    "teams",
    "weixin",
    "imessage",
    # WhatsApp is the sharpest case on this list: its transport is the operator's
    # OWN account, paired as a linked device, so a seeded pod booting it live would
    # send from the operator's real number using a credential that is not an env
    # var this env can scrub (the session store lives under the data home).
    "whatsapp",
    "feishu",
)


def _force_seed_agent_security(data: dict) -> None:
    """Keep a copied config from disabling the pod agent's isolation floor.

    A fixture or explicit seed directory is data, not authority to unconfine the
    agent that will inspect it. ``auto`` selects the platform backend and fails
    closed when none exists; both opt-outs are reset so a copied live config
    cannot turn that refusal into unsandboxed execution or suppress its warning.
    Other agent settings survive for realistic fixtures.
    """
    if not isinstance(data.get("agent"), dict):
        data["agent"] = {}
    agent = data["agent"]
    agent["sandbox"] = "auto"
    agent["sandbox_allow_unsandboxed_exec"] = False
    agent["sandbox_allow_no_isolation"] = False


def _apply_seed_config_floor(data: dict) -> None:
    """Disable self-activating sections and restore the agent sandbox floor."""
    for section in SEED_DISABLED_SECTIONS:
        if not isinstance(data.get(section), dict):
            data[section] = {}
        data[section]["enabled"] = False
    # The tunnel section's second switch: left on, a seeded pod would dial the
    # operator's Kiro relay with the operator's lease credential.
    data["tunnel"]["relay_enabled"] = False
    _force_seed_agent_security(data)


def sanitized_seed_config(seed_dir: Path) -> dict | None:
    """Read ``<seed_dir>/config.json`` and return it with ``enabled`` forced to
    False on every ``SEED_DISABLED_SECTIONS`` section, or None if it can't be
    safely sanitized (no file / bad JSON / sensitive path). Never copies any other
    state (DB / sessions / crons)."""
    # ``--seed`` is a user-supplied path: refuse to read from a sensitive /
    # credential location before touching the file. Resolve first so a symlink or
    # ".." can't smuggle past the guard.
    from kiro_crew.security import is_sensitive_path

    src_cfg = seed_dir / "config.json"
    if is_sensitive_path(os.path.realpath(str(src_cfg))):
        print(f"WARN: refusing to read seed config from sensitive path: {src_cfg} — skipping seed")
        return None
    if not src_cfg.is_file():
        return None
    try:
        data = json.loads(strip_utf8_bom(src_cfg.read_text(encoding="utf-8")))
    except (OSError, ValueError):
        print("WARN: could not parse seed config.json — skipping seed (pod boots blank)")
        return None
    if not isinstance(data, dict):
        return None
    _apply_seed_config_floor(data)
    # A copied instance label names the seed's gateway, not this pod: kept, the
    # pod's tab and its transfers would claim to be that gateway.
    if isinstance(data.get("dashboard"), dict):
        data["dashboard"].pop("instance_label", None)
        # Favorites belong to the seed's owner and can name projects on their host.
        data["dashboard"].pop("session_favorites", None)
    return data


#: Name endings :func:`build_pod_env` scrubs from the inherited environment (outside
#: ``AWS_*`` and :data:`_POD_ENV_SCRUB_PASS_THROUGH`): a secret the pod's gateway has no
#: use for, such as ``OPENAI_API_KEY`` or ``DB_PASSWORD``, must not ride into a pod.
_POD_ENV_SCRUB_SUFFIXES: tuple[str, ...] = ("_TOKEN", "_API_KEY", "_SECRET", "_PASSWORD", "_PAT")

#: Keys that match :data:`_POD_ENV_SCRUB_SUFFIXES` but a pod needs. ``KIRO_API_KEY``
#: is the pod agent's model credential (``auth.provider`` reads it; the credential
#: roster scrub below keeps it for the same reason).
_POD_ENV_SCRUB_PASS_THROUGH: frozenset[str] = frozenset({"KIRO_API_KEY"})

#: Keys :func:`build_pod_env` also keeps for a ``pod exec`` command (never the pod's
#: gateway): the eval arms' own sign-in keys (``eval.arms`` ``env_keys``, here
#: ``ClaudeCodeArm``'s ``ANTHROPIC_API_KEY``), which ``kirocrew pod exec NAME eval``
#: reads from the shell the operator ran it in.
_POD_EXEC_SCRUB_PASS_THROUGH: frozenset[str] = frozenset({"ANTHROPIC_API_KEY"})


def build_pod_env(
    cfg: PodConfig,
    home_dir: Path,
    port: int,
    checkout: Path,
    *,
    skip_model_download: bool = False,
    host_home: str = "",
    for_exec: bool = False,
) -> dict[str, str]:
    """Construct the isolated gateway environment for a pod.

    Scrubs messaging-identity creds so the pod can't inherit and re-use the live
    plane's Slack / WeCom / Telegram / Teams / Feishu identity via the systemd
    --user manager env: ``SLACK_*``, ``WECOM_*`` (WECOM_BOT_ID / WECOM_SECRET),
    ``MICROSOFT_APP_*``, ``FEISHU_*`` and every non-AWS name ending in
    ``_TOKEN``, ``_API_KEY``, ``_SECRET``, ``_PASSWORD`` or ``_PAT`` (covers
    ``TELEGRAM_BOT_TOKEN``, ``OPENAI_API_KEY``, ``AZURE_DEVOPS_EXT_PAT``), except
    the keys in ``_POD_ENV_SCRUB_PASS_THROUGH`` that a pod needs (and, with
    *for_exec*, the eval keys in ``_POD_EXEC_SCRUB_PASS_THROUGH``). Teams and Feishu
    each keep their own prefix because ``MICROSOFT_APP_ID`` /
    ``MICROSOFT_APP_TENANT_ID`` / ``FEISHU_APP_ID`` match no suffix. The loader's complete credential roster is then scrubbed except for
    ``KIRO_API_KEY`` (the pod agent's model credential) and ``KIROCREW_OWNER_ID``
    (dashboard ownership, not a channel or source-provider identity). Provider CLI
    config roots are redirected beneath the pod home so ``gh``, ``glab`` and ``az``
    cannot reuse the operator's persisted login sessions through the deliberately
    inherited real ``HOME``. ``AWS_*`` is kept on purpose (pods run agent turns),
    and the generic suffix scrub deliberately excludes ``AWS_`` so
    ``AWS_SESSION_TOKEN`` survives intact. Config-level channel enables are
    additionally forced off by ``sanitized_seed_config`` (defense-in-depth).

    ``KIROCREW_OS_HOME`` points the pod's own :mod:`kiro_crew.mcp_grant` reads
    (mint, status, disconnect, mcp_discovery's remote probe -- all resolved
    through ``config.paths.kiro_oauth_cache_home``) at a dedicated
    ``<home_dir>/os-home`` tree INSTEAD of the real host home. Without this a
    pod's gateway process stats and unlinks MCP OAuth grant artifacts under the
    REAL ``~/.aws/sso/cache`` -- so a Connections card in the pod reads
    "Connected" from a grant the operator minted on the real machine, and a
    grant minted inside the pod is a real, durable machine-level credential
    that OUTLIVES ``pod down``. This directory is nested INSIDE ``home_dir`` so
    ``cleanup_home``'s teardown reclaims it with everything else. Nothing from
    the host is copied into it (see ``_seed_pod_os_home``), so it holds only the
    grants the pod itself makes.

    ``skip_model_download`` boots the pod in the documented no-embedding-model
    mode by exporting ``KIROCREW_SKIP_MODEL_DOWNLOAD=1`` into THIS env only. It is
    a value in the returned mapping, never a write to the operator's shell,
    profile or real data home -- the whole point is that a load test can run
    embedding-free without the host losing its own model. The pod then serves
    memory and knowledge search through the keyword fallback, which is a
    supported mode rather than a broken one, so the instance stays usable.

    Deliberately the existing skip-download switch rather than a
    ``KIROCREW_EMBED_MODEL_URL`` pointed at an unreachable host. That spelling
    reaches the same end state only after the downloader has spent its full
    attempt budget on HTTPS requests to a host chosen to fail, and it carries a
    live footgun: :func:`kiro_crew.embeddings._resolve_model_url` IGNORES any
    override that is not ``https://`` and falls back to the real CDN, so one
    malformed sentinel downloads the very model the option exists to avoid.
    """
    os_home = home_dir / "os-home"
    env = {
        **os.environ,
        "HOME": os.environ.get("HOME", str(Path.home())),
        "GH_CONFIG_DIR": str(home_dir / ".config" / "gh"),
        "GLAB_CONFIG_DIR": str(home_dir / ".config" / "glab-cli"),
        "AZURE_CONFIG_DIR": str(home_dir / ".azure"),
        "AZURE_EXTENSION_DIR": str(home_dir / ".azure" / "cliextensions"),
        "KIROCREW_HOME": str(home_dir),
        "KIROCREW_OS_HOME": str(os_home),
        "KIROCREW_PORT": str(port),
        "KIROCREW_PROJECT_DIR": str(checkout),
        # Declare pod identity. A pod is ephemeral by construction — `pod down`
        # deletes this home and the checkout venv — so the agent-spec write guard
        # keys on THIS marker rather than on "has an isolated KIROCREW_HOME",
        # which would also catch a CI test gateway or a user who simply relocated
        # their data home, and wrongly stop both from writing their own specs.
        "KIROCREW_POD": "1",
        # The pod's OWN kiro user home, so its agent specs, prompts, skills and
        # chat transcripts all live under the pod instead of the machine-wide
        # ``~/.kiro``. This is what stops a pod boot from rewriting the real
        # install's specs -- and, just as importantly, stops a pod that was merely
        # BLOCKED from rewriting them falling back to the shared spec, whose env
        # pins the LIVE data home (so a pod's ``learn_add`` would have written the
        # real lessons). Safe only because every KiroCrew reader of the transcripts
        # dir now resolves through ``kiro_sessions_dir()``; without that the pod
        # would write sessions somewhere KiroCrew never looks and lose resume.
        # Inside the pod HOME so ``pod down``'s teardown reclaims it.
        "KIRO_HOME": str(home_dir / "kiro"),
        # Give the pod its OWN workspace root. Without this, `workspace_root()`
        # finds no `KIROCREW_WORKSPACE` and no `config_dir()/workspace_dir` file in
        # a fresh pod home, so it falls through to the platform default under the
        # REAL `HOME` — and every agent turn in the pod (a `chat`/`run`/`tui`
        # through `pod exec`, and the pod gateway's own sessions) would read and
        # WRITE the live workspace. `KIROCREW_WORKSPACE` is the documented override
        # (config/loader_locations.py `workspace_root`, used as-is) and `eval/runner.py`
        # already scopes a run the same way, so this is the existing mechanism rather than new
        # resolution behaviour. Placing it inside the pod HOME means `pod down`'s
        # teardown removes it with everything else.
        "KIROCREW_WORKSPACE": str(home_dir / "workspace"),
        # Pin the bind address to the SAME loopback every pod-plane client dials.
        # `health()` and `mint_token()` connect to `http://127.0.0.1:<port>`, and
        # the ownership attestation vouches for
        # "the process our sidecar names" — never for which ADDRESS that process
        # bound. An inherited KIROCREW_BIND (the official image exports
        # `0.0.0.0`; a user shell can carry `::1`) flows through the systemd
        # --user manager env into the pod gateway, which reads it in
        # dashboard/urls.py. On `::1` the gateway would serve the IPv6 loopback
        # while 127.0.0.1:<port> stays free for a foreign local process to bind
        # — a fresh, truthful attestation would then authorize a mint whose HTTP
        # request lands on the foreigner. Pinning collapses the listener and the
        # attestation onto one address; it also stops a stray `0.0.0.0` from
        # exposing a pod beyond the host.
        #
        # `pod_api()` is deliberately NOT in that list: it spells the same URL,
        # but only so the gateway's Host check sees what it would on TCP — the
        # connection itself goes over the pod's unix socket, which no bind address
        # can redirect. It needs no pin, and that is the point.
        "KIROCREW_BIND": "127.0.0.1",
        # The pod's OWN venv leads PATH, ahead of cfg.gateway_path (which starts
        # with ~/.local/bin). Without this a bare `kirocrew` inside a pod — an
        # agent bash turn, a subprocess, `_resolve_kirocrew_bin()`'s "console-script on
        # PATH" probe — resolves the machine-wide shim instead of the checkout
        # under test, so the pod silently exercises the global install and stays
        # coupled to a symlink it does not own.
        "PATH": os.pathsep.join([str(prov.venv_bin_dir(checkout)), cfg.gateway_path]),
    }
    for key in [
        k
        for k in env
        if k.startswith("SLACK_")
        or k.startswith("WECOM_")
        or k.startswith("MICROSOFT_APP_")
        or k.startswith("FEISHU_")
        or k.startswith("JIRA_TOKEN_")
        or (
            k.endswith(_POD_ENV_SCRUB_SUFFIXES)
            and not k.startswith("AWS_")
            and k not in _POD_ENV_SCRUB_PASS_THROUGH
        )
    ]:
        if not (for_exec and key in _POD_EXEC_SCRUB_PASS_THROUGH):
            env.pop(key, None)
    from kiro_crew.config.loader import CRED_KIRO_API_KEY, CRED_OWNER_ID, CREDENTIAL_KEYS

    for key in set(CREDENTIAL_KEYS) - {CRED_KIRO_API_KEY, CRED_OWNER_ID}:
        env.pop(key, None)
    # Cross-plane guard: a gateway-descended caller inherits the LIVE
    # gateway's KIROCREW_BOUND_PORT (dashboard.server._export_bound_port).
    # Inside a pod env it would name the wrong plane — the pod's own
    # KIROCREW_PORT above is the target — so drop it unconditionally rather
    # than rely on resolution precedence alone.
    env.pop("KIROCREW_BOUND_PORT", None)
    # Same cross-plane guard for the companion host evidence (exported only
    # for specific-interface binds — see dashboard.server).
    env.pop("KIROCREW_BOUND_HOST", None)
    # An agent session's temp dir is its scratch under the caller's data home,
    # which every sandbox masks; a `pod exec` child that works there (`eval`
    # builds its workspace under TMPDIR) would hand its agent a missing cwd.
    # Only values under that scratch root go; the user's own temp dir stays.
    from kiro_crew.agent_scratch import drop_inherited_scratch_env

    drop_inherited_scratch_env(env)
    env_overrides.share_host_kas_engines(env)
    # The host's dashboard socket, only while the pod_host_sign_in preview is on
    # in *host_home* (the data home of the host that ran `pod up`): the pod's
    # bundled KAS engine borrows the host's Crew sign-in through it.
    from kiro_crew import pod_host_sign_in

    pod_host_sign_in.apply_to_pod_env(env, cfg.live_port, host_home)
    if skip_model_download:
        # Set AFTER the scrub loop so no present-or-future scrub pattern can strip
        # the guarantee back out.
        env[SKIP_MODEL_DOWNLOAD_ENV] = "1"
        # The switch gates only the DOWNLOAD (embeddings.ensure_model). An inherited
        # KIROCREW_EMBED_MODEL_PATH is read FIRST by resolve_custom_model, so with it
        # in place the pod would load the operator's custom GGUF and embed while the
        # journal says it does not -- a load measurement wrong in exactly the
        # direction this option exists to control. Drop every embed-model override
        # with the switch so the returned mapping describes one mode. The URL
        # override is moot once nothing downloads; it goes too so the mapping cannot
        # say two things at once.
        for key in EMBED_MODEL_OVERRIDE_ENVS:
            env.pop(key, None)
    return env


def _close_fd(fd: int) -> None:
    """Close *fd*, ignoring an already-closed descriptor."""
    try:
        os.close(fd)
    except OSError:
        pass


def _ensure_pod_dir(target: Path, *, what: str) -> None:
    """Create-if-absent *target* as an owner-only directory, refusing planted links.

    THE directory half of the boot path's write hardening, and the companion to
    :func:`pinned_fs.write_file_pinned`. Returns nothing on purpose: an earlier
    revision handed the caller a raw descriptor to ``fchmod``, which made the mode
    the caller's problem and does not exist on the platform where ``fchmod`` is a
    no-op. The mode is applied here, through the descriptor where there is one.

    The ANCESTOR chain is created by name first, deliberately: ``pinned_fs``
    creates only the final component, and the chain above a pod home is the pod
    ROOT (``~/.kiro/crew/pods`` by default), which is host-owned state this module
    already creates by name in two other places. What is agent-influenced is the
    pod's own directory and everything under it, and that is what gets pinned.

    Platform split matches :func:`pinned_fs.write_file_pinned` exactly -- pinned
    create plus ``fchmod`` where :func:`pinned_fs.supports_pinned_walk` holds, and
    elsewhere the ``lstat`` link refusal (the everywhere-floor) plus a by-name
    ``mkdir``. Raises :class:`PodError` on a planted link or an unusable component;
    ``boot`` converts that into a recorded terminal refusal.
    """
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        raise PodError(f"could not create the parent of {what} {target}: {exc}") from exc
    if not pinned_fs.supports_pinned_walk():
        existing = pinned_fs.lstat_by_name(target)
        if existing is not None and stat.S_ISLNK(existing.st_mode):
            raise PodError(f"refusing to use {what} {target}: it is a symbolic link")
        try:
            target.mkdir(mode=0o700, exist_ok=True)
            os.chmod(target, stat.S_IRWXU)
        except OSError as exc:
            raise PodError(f"could not prepare {what} {target}: {exc}") from exc
        return
    fd = pinned_fs.create_and_open_dir_pinned(target, what=what, refusal=PodError)
    try:
        os.fchmod(fd, stat.S_IRWXU)  # mkdir's mode is umask-masked; this is not
    except OSError as exc:
        raise PodError(f"could not tighten {what} {target}: {exc}") from exc
    finally:
        _close_fd(fd)


# Compatibility facade. A re-exported name is ABSENT from this module's own
# namespace on purpose: ``__getattr__`` runs only for a name the module does not
# hold, so a binding here would shadow the owner for every later read, and a
# patch of ``rt.<name>`` would reach nothing the owner's code reads.
#: Owner module -> every name this module re-exports from it: the names the owner
#: defines, plus the imports that moved there with their reader, so each name keeps
#: resolving here (a patch of ``rt.find_port_listeners`` has to land where
#: ``port_owner`` reads it). A re-exported MODULE resolves for its attributes only.
_EXPORTS_BY_OWNER: dict[str, tuple[str, ...]] = {
    "kiro_crew.pod.runtime_ports": (
        "AUTO_PORT_KEY",
        "_MAX_PEER_ENV_BYTES",
        "_MAX_PORT_DIGITS",
        "_peer_effective_port",
        "_pinned_port",
        "_port_from_env",
        "_port_is_free",
        "_ports_claimed_by_other_pods",
        "_posix_cksum",
        "_read_peer_env",
        "_walk_band_for_free",
        "allocate_port",
        "derive_port",
        "operator_pinned",
        "socket",
    ),
    "kiro_crew.pod.runtime_attestation": (
        "OWNER_FOREIGN",
        "OWNER_POD",
        "OWNER_UNPROVEN",
        "_pod_pid_record_path",
        "_pod_recorded_pid",
        "_unproven_remedy",
        "attributed_descendants",
        "find_port_listeners",
        "listening_pid_tool_available",
        "loopback_owner_pids",
        "port_owner",
        "process_start_time",
        "run_marker",
    ),
    "kiro_crew.pod.runtime_client": (
        "API_BODY_MAX_BYTES",
        "API_METHODS",
        "API_READ_METHODS",
        "API_TIMEOUT_SECS",
        "HEALTH_FOREIGN",
        "_MAX_ECHOED_DETAIL_LEN",
        "_MINT_403_BODY_CAP",
        "_POD_RECREATE",
        "_attested_gateway_tcp_verifier",
        "_attested_gateway_verifier",
        "_authenticated_url",
        "_mint_403_cause",
        "_pod_mint_secret",
        "_pod_secret_candidates",
        "_pod_secret_path",
        "_probe_health",
        "_read_capped",
        "_read_pod_secret_file",
        "_scrub_json_tokens",
        "_scrub_token",
        "_scrub_token_string",
        "_terminal_safe_detail",
        "api_path",
        "get_peer_pid",
        "health",
        "http",
        "loopback_urlopen",
        "mint_token",
        "pod_api",
        "published_credential",
        "tcp_verified_urlopen",
        "unix_socket_urlopen",
    ),
    "kiro_crew.pod.runtime_home": (
        "SeedError",
        "_CREATE_ATTEMPTS",
        "_HOME_RECLAIM_ATTEMPTS",
        "_HOME_RECLAIM_PAUSE_SECS",
        "_fixture_name_from_manifest_text",
        "_open_seed_regular_file",
        "_pin_created_dir_windows",
        "_pin_outermost_existing_windows",
        "_prepare_seeded_home_dir",
        "_prepare_seeded_home_fd",
        "_refuse_reparse_chain",
        "_remove_staged_sign_in_copies",
        "_rmtree_bounded",
        "_seed_home_windows",
        "_seed_pod_os_home",
        "_seed_pod_os_home_windows",
        "_seeded_scenario_from_fd",
        "_seeded_scenario_in_dir",
        "_staged_sign_in_dirs",
        "_surviving_entries",
        "atomic_write_at",
        "cleanup_home",
        "is_link_or_junction",
        "is_scenario_ref",
        "left_behind_homes",
        "orphan_homes",
        "pin_directory",
        "resolve_seed_scenario",
        "resolved_pod_home",
        "seed_home_from_scenario",
        "seed_mod",
        "seeded_scenario_in_home",
        "store_mappings",
        "write_pod_config",
    ),
    "kiro_crew.pod.runtime_lifecycle": (
        "DRAIN_TIMEOUT_SECS",
        "HOME_IN_USE_MARKER",
        "RECLAIMED_MARKER",
        "_CGROUP_ROOT",
        "_install_pod_dropin",
        "_refresh_stale_unit",
        "_stop_pod_launchd",
        "_stop_pod_windows",
        "_write_and_load_unit",
        "cgroup_procs_file",
        "drain_cgroup",
        "halt_pod",
        "install_backend",
        "loaded_teardown_hook",
        "restart_pod",
        "start_pod",
        "stop_pod",
        "time",
        "unit_mod",
    ),
    "kiro_crew.pod.runtime_boot": (
        "EXIT_PROVISIONING",
        "EXIT_REFUSED_UNRECOVERABLE",
        "TERMINAL_BOOT_EXIT_CODES",
        "_POD_EQUIVALENT",
        "_POD_SAFE_VERBS",
        "_boot_unguarded",
        "_clear_refusal",
        "_record_refusal",
        "_refuse",
        "boot",
        "exec_in_pod",
        "pod_context",
        "refusal_reason",
        "require_pod_safe_verb",
        "target_supports_flag",
        "terminal_exit_code",
    ),
}


def _index_exports() -> dict[str, str]:
    """Invert :data:`_EXPORTS_BY_OWNER`, refusing a name with two homes."""
    index: dict[str, str] = {}
    for module_name, names in _EXPORTS_BY_OWNER.items():
        for name in names:
            if name in index or name in globals():
                raise RuntimeError(f"pod runtime name {name!r} has two owners")
            index[name] = module_name
    return index


#: Re-exported name -> the dotted NAME of its owner, never the module object: the
#: owner is read from :data:`sys.modules` on each use, so a module purged and
#: imported again is seen at once instead of this table forwarding to the old copy.
_EXPORTS: dict[str, str] = _index_exports()


def _owner(name: str) -> ModuleType:
    """Return the module that owns re-exported *name*, resolved on each access.

    ``importlib.import_module`` is the resolution rather than a mapping kept here.
    It answers from :data:`sys.modules`, the one place a module is stored, so a
    purged or replaced owner is seen at once; and it waits on that module's import
    lock while its body is still running, where a bare ``sys.modules`` read would
    hand a thread a half-built owner another thread is still importing.
    """
    return importlib.import_module(_EXPORTS[name])


# Hidden from type checkers: mypy types every unknown attribute of a module that
# defines ``__getattr__`` as ``Any``, so a mistyped or removed ``rt.<name>`` would
# type-check. mypy sees every public re-export through the ``TYPE_CHECKING`` imports.
if not TYPE_CHECKING:

    def __getattr__(name: str) -> Any:
        """Read a re-exported name from the module that owns it (:pep:`562`)."""
        if name not in _EXPORTS:
            raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
        return getattr(_owner(name), name)


def __dir__() -> list[str]:
    return sorted(set(globals()) | set(_EXPORTS))


def _refuse_module_rebind(name: str, current: object) -> None:
    """Refuse to rebind or delete a MODULE through this namespace, loudly.

    Every pod runtime module imports its own binding of the modules it uses, so
    replacing ``rt.time`` or ``rt.launchd`` here would reach one reader and leave the
    others on the real module -- a patch that silently misses. Its attributes are
    shared by every reader, so that is what a test patches.
    """
    label = getattr(current, "__name__", name)
    raise AttributeError(
        f"{__name__}.{name} is the shared module {label!r}; rebinding it here "
        f"would reach only one pod runtime module. Patch its attributes instead."
    )


class _ReExportModule(ModuleType):
    """Send a write or delete of a re-exported name to the module that owns it.

    Binding it here instead would shadow the owner for every later read, because
    ``__getattr__`` runs only for a name this module does not hold. Forwarded, a
    ``monkeypatch`` or ``mock.patch`` round-trips: ``mock.patch`` restores a name
    this module does not hold by deleting it and setting it back. With
    ``create=True`` it skips the set, which would leave the owner without the name,
    so ``test/test_pod_runtime_refactor_create_guard.py`` fails on any such patch.

    A name in :data:`_MODULE_NAMES` is refused both ways, by name: writing anything
    but the module it already holds, or deleting it. Any other name takes any value,
    a module included, and gives it back.
    """

    def __setattr__(self, name: str, value: Any) -> None:
        if name in _MODULE_NAMES and value is not getattr(self, name, None):
            _refuse_module_rebind(name, getattr(self, name, None))
        if name in _EXPORTS:
            setattr(_owner(name), name, value)
        else:
            super().__setattr__(name, value)

    def __delattr__(self, name: str) -> None:
        if name in _MODULE_NAMES:
            _refuse_module_rebind(name, getattr(self, name, None))
        if name in _EXPORTS:
            delattr(_owner(name), name)
        else:
            super().__delattr__(name)


# Every owner is imported here, once this module has bound all of its own names: an
# owner reads the core as ``runtime.<name>``, so it cannot load before them. Loading
# them now rather than on first use takes each owner's module-level bindings --
# ``from kiro_crew.platform_compat import pin_directory`` among them -- when this
# module is imported, as they were when the runtime was one module. On first use,
# that moment could fall inside a test's patch of the source module, and the owner
# would keep the patched value for the rest of the process.
for _module_name in _EXPORTS_BY_OWNER:
    importlib.import_module(_module_name)
del _module_name

#: The names, here or on an owner, that are bound to a MODULE once every owner has
#: loaded. Fixed by name rather than judged by the value a name holds at the moment
#: of a write, so a function patched with a module stub is still undone, and a
#: module name stays refused whatever it was last set to.
_MODULE_NAMES = frozenset(
    name
    for name, value in [
        *globals().items(),
        *((name, getattr(_owner(name), name)) for name in _EXPORTS),
    ]
    if isinstance(value, ModuleType) and not name.startswith("__")
)

# Installed once this module's own names are bound and its owners have loaded, so
# the forwarding is live for every caller but never runs during either.
sys.modules[__name__].__class__ = _ReExportModule

# ``from kiro_crew.pod.runtime import *`` consults this list and never reaches
# ``__getattr__``, so without it a star import would carry only the names this
# module binds itself. It is DERIVED from the two authorities -- what this module
# binds and the re-export table -- so it is not a third list to keep in step.
__all__ = sorted(name for name in set(globals()) | set(_EXPORTS) if not name.startswith("_"))
