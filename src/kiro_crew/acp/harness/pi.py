"""pi, launched one process per session by ``AcpClient`` through the pi-acp adapter.

TWO components, and the split is the whole shape of this harness: ``pi-acp`` is a
third-party Node stdio adapter that serves ACP and spawns the ``pi`` coding agent as
``pi --mode rpc --no-themes``; ``pi`` itself has no ``acp`` subcommand. Either can be
absent on its own, so the resolver, the probe and the not-found message each name
both.

pi runs no permission gate of its own, so Crew loads one INTO it: the shipped gate
extension is verified against its pinned digest and sealed into an owner-only
artifact directory, a launcher the adapter is told to run in place of ``pi``
appends it, and a read-back child asks pi's own command registry whether the sealed
copy loaded. A session that cannot establish that is refused before its process
starts. The artifact directory and the seal are shared with the DeepSeek Harness,
whose gate plugin rides the same machinery (:mod:`kiro_crew.acp.harness.deepseek`).
"""

from __future__ import annotations

import asyncio
import base64
import functools
import hashlib
import json
import logging
import os
import re
import shlex
import shutil
import stat
import subprocess as subprocess_mod
import tempfile
import threading
import uuid
from collections.abc import Collection, Iterator
from contextlib import contextmanager, suppress
from pathlib import Path
from typing import Any

from kiro_crew import acp_tool_gate, agent_sdk
from kiro_crew import env as env_mod
from kiro_crew import platform_compat
from kiro_crew.acp import launch as launch_mod
from kiro_crew.acp.harness.base import ProcessAdapter, ProcessSession, SpawnContext, SpawnPlan
from kiro_crew.acp.harness.pi_node import (
    PiNodeChoice,
    ProbeWrap,
    choose_pi_node,
    node_engine_floor,
)
from kiro_crew.acp.harness.pi_steer import PiSteerChannel, new_pi_steer_channel
from kiro_crew.acp.kas_tool_limits import kas_globs
from kiro_crew.acp.mcp_session_report import (
    WITHHELD_NAME_REFUSED,
    WITHHELD_TOOL_LIMIT,
    WITHHELD_TRANSPORT_REFUSED,
)
from kiro_crew.acp.pi_mcp_registration import REGISTRATION_ENV, registration_path
from kiro_crew.acp.transport_errors import AcpError, AcpToolGateUnroutable, PiGateExtensionTampered
from kiro_crew.agent_sdk.backends import (
    ACP_BACKEND_NODE_ADAPTER_PACKAGES,
    ACP_BACKEND_PI,
    ACP_BACKEND_PROCESS_NAMES,
    NODE_ADAPTER_ENTRY_SEGMENTS,
    PI_ACP_TESTED_VERSION,
)
from kiro_crew.atomic_write import replace_with_retry
from kiro_crew.config.paths import config_dir
from kiro_crew.env import describe_search_path
from kiro_crew.json_line import parse_json_object_line
from kiro_crew.mate_worker import MATE_CONDUCTOR_AGENT, MATE_WORKER_AGENT
from kiro_crew.mcp_gateway.session_servers import whole_server_stubs
from kiro_crew.sandbox import scrub_agent_subprocess_env, wrap_argv, wrap_argv_async

# The client's logger name: these lines have always been filed under it.
logger = logging.getLogger("kiro_crew.acp.client")

__all__ = [
    "PI_ACP_BIN",
    "PI_ACP_NPM_PKG",
    "PI_BIN",
    "PI_GATE_EXTENSION_SHA256",
    "PI_INSTALL_COMMAND",
    "PI_MIN_VERSION",
    "PI_NPM_PKG",
    "PI_WINDOWS_MIN_VERSION",
    "PiLaunch",
    "pi_gate_extension_path",
    "pi_min_version",
]


PI_ACP_BIN = ACP_BACKEND_PROCESS_NAMES[ACP_BACKEND_PI]

PI_ACP_NPM_PKG = ACP_BACKEND_NODE_ADAPTER_PACKAGES[ACP_BACKEND_PI]

_PI_ACP_PKG_ENTRY = Path(PI_ACP_NPM_PKG, *NODE_ADAPTER_ENTRY_SEGMENTS)

# The adapter imports @agentclientprotocol/sdk like every Node adapter, so an entry
# script without the hoisted dependency dies at ESM import -- after the spawn.
_PI_ACP_DEP_MARKER = launch_mod.ACP_SDK_DEP_MARKER

# Explicit adapter override, spelled the way the two sibling adapters spell theirs.
_ENV_PI_ACP_BIN = "PI_ACP_BIN"

PI_BIN = "pi"

PI_NPM_PKG = "@earendil-works/pi-coding-agent"

# The adapter's OWN override for the agent executable it spawns. Read here as the
# operator's choice of ``pi`` binary, and then SET in the child's environment to
# Crew's gate launcher, which execs that choice with the extension flag appended.
_ENV_PI_ACP_PI_COMMAND = "PI_ACP_PI_COMMAND"

# The adapter at its tested release. No release of the agent is named anywhere Crew
# reads (its one check is the ``PI_MIN_VERSION`` floor), so the agent is the latest.
PI_INSTALL_COMMAND = f"npm i -g {PI_ACP_NPM_PKG}@{PI_ACP_TESTED_VERSION} {PI_NPM_PKG}"

# What the adapter passes when it spawns the agent, verbatim from its source. The
# read-back runs the gate launcher with exactly these so what it observes is the
# process the session will be served by.
_PI_RPC_ARGS = ("--mode", "rpc", "--no-themes")

_PI_EXTENSION_FLAG = "--extension"

# The RPC verb whose answer IS the read-back: pi lists every command each loaded
# extension registered, with the file it came from.
_PI_READBACK_REQUEST = {"type": "get_commands", "id": "kiro-crew-gate-readback"}

# Bounded like the opencode read-back; measured at ~0.5s on a loaded dev desktop.
_PI_READBACK_TIMEOUT_S = 30.0

# The oldest ``pi`` the adapter can drive. pi-acp sends RPC commands that older
# releases do not have, and it does not check the version itself. Driven against
# a local model: pi-acp 0.0.34 fails ``session/new`` on pi 0.80.x ("Unknown
# command: get_available_thinking_levels") and waits forever on 0.73.1, and
# pi-acp 0.0.33 never ends a turn on pi 0.80.3 or older. Both drive 0.81.0,
# which is the floor pi-acp 0.0.34 documents. Without this check the chat just
# spins, because nothing below names the version as the cause.
#
# The floor is 0.99.2. 0.99.0 added pi's built-in MCP support and the extension API
# the gate uses to carry Crew's servers in (``pi.registerMcpServer``,
# ``pi.getMcpServers``; see :func:`pi_mcp_handoff_payload`), and 0.99.2 is the
# release that names an MCP tool ``mcp__<server>__<tool>`` with every server
# character outside ``[A-Za-z0-9_]`` written as ``_``, the spelling the gate's
# shadow refusal matches. Driven with pi-acp 0.0.34 and the shipped extension: on
# 0.99.2 and 1.2.0 a handed-off stdio server is asked ``tools/call`` and a
# same-named server in pi's ``mcp.json`` is refused; on 0.99.0 the server mounts
# under its raw name (``mcp__probe-server__echo``). On an older pi the gate would
# load and the session would hold none of Crew's tools, while the card says it
# holds them.
PI_MIN_VERSION = (0, 99, 2)
PI_WINDOWS_MIN_VERSION = (1, 1, 0)

# Every npm name pi has shipped under. The old one stopped at 0.73.1, so an
# install made under it is always below the floor; it is named so that install
# is recognised and refused rather than read as "version unknown".
_PI_NPM_PACKAGE_NAMES = frozenset({PI_NPM_PKG, "@mariozechner/pi-coding-agent"})

# How far up from the resolved executable to look for pi's package.json.
_PI_MANIFEST_SEARCH_DEPTH = 4

# The per-session nonce the gate extension reads and echoes in its dialogs, so
# the dispatch parser accepts only envelopes this session's own extension wrote.
_ENV_PI_GATE_SESSION = "KIROCREW_PI_GATE_SESSION"

# Windows: the folder the ``.cmd`` launcher changes into before it runs pi
# (:func:`_pi_launch_dir`). cmd.exe cannot keep a network (UNC) folder as its
# current directory, so it starts in the Windows directory instead. Read from the
# environment rather than written into the shared launcher, which cmd decodes in
# the OEM page: an environment value reaches cmd whole.
_ENV_PI_LAUNCH_DIR = "KIROCREW_PI_LAUNCH_DIR"

# Windows: the Node the ``.cmd`` launcher runs pi's script under. From the environment
# for the same reason: a user's Node folder may hold a character the OEM page lacks.
_ENV_PI_NODE = "KIROCREW_PI_NODE"

# Names the per-session MCP handoff file in the child's environment. The PATH
# travels in the environment, never the servers: an element's ``env`` can carry a
# credential, and the agent's own shell tool prints this process's environment.
_ENV_PI_MCP_HANDOFF = "KIROCREW_PI_MCP_HANDOFF"

# The key that opens THIS spawn's handoff file (hex), on the child's environment
# alone, so the file is ciphertext to every other session that can read the leaf.
_ENV_PI_MCP_KEY = "KIROCREW_PI_MCP_KEY"

# How long a session's first run waits for the handed-off servers to list their
# tools, in ms (the gate extension's ``before_agent_start``), on top of pi's own
# ten-second first-prompt hold. pi applies a cancel sent during that hook only once
# the run starts, so the wait stays under the client's cancel grace
# (``client_timeouts._CANCEL_GRACE_SECS``, 10 s): a Stop pressed while the extension
# waits is still acknowledged in time. The extension caps any value at 8 s.
_ENV_PI_MCP_WAIT_MS = "KIROCREW_PI_MCP_WAIT_MS"
PI_MCP_STARTUP_WAIT_MS = 8_000

# Set for the spawn of a Bot's worker, a Bot's own chat or a conductor alone, whose
# grant is the handed-off servers: the gate extension then runs pi's MCP support with
# no config of its own in place of pi's built-in one, which reads pi's ``mcp.json``
# files (``kiro_crew_tool_gate.ts``).
_ENV_PI_MCP_GRANT_ONLY = "KIROCREW_PI_MCP_GRANT_ONLY"

# The handoff file's marker, beside the session nonce it is bound to.
_PI_MCP_HANDOFF_MARKER = "kiro-crew-mcp"

_HELD_MCP_HANDOFFS: dict[str, None] = {}
_HELD_MCP_HANDOFFS_LOCK = threading.Lock()

# pi's own rule for a server name; a name outside it makes ``registerMcpServer``
# throw, so such an element is left out here and logged instead.
_PI_MCP_SERVER_NAME_RE = re.compile(r"[A-Za-z0-9_-]+")

# SHA-256 of the shipped gate extension. The file lives in the package tree,
# which on a source or user install an agent's own file tools may be able to
# write; a read-back that matched the probe by name and path alone would accept
# a rewritten gate. So the packaged bytes are verified against this digest at
# every spawn, copied into the owner-only sandbox run directory, and THAT copy is
# what the harness loads and what the read-back must name. Pinned by
# ``test_acp_pi_backend``, so editing the extension is a deliberate two-file edit.
# The digest is over the LF form of the bytes (``_pi_gate_extension_bytes``): the
# file is text, and a Windows checkout with ``core.autocrlf`` rewrites it CRLF, so a
# digest over the raw bytes would read every Windows install as tampered and refuse
# every pi session there. ``.gitattributes`` pins the checkout LF as well; the
# normalization here is what keeps the property from resting on a repo-config line.
PI_GATE_EXTENSION_SHA256 = "9414349f26db3b14d22605c54ecdc85e71a462e1f27055a794ad0ca38ed63d63"

_pi_acp_argv_cache: tuple[list[str] | None, str] | object = launch_mod._UNRESOLVED

_pi_bin_cache: tuple[str | None, str] | object = launch_mod._UNRESOLVED

_pi_gate_launcher_cache: dict[tuple[str, str, tuple[str, ...]], str] = {}


def _resolve_pi_acp_bin() -> tuple[list[str] | None, str]:
    """Find the pi-acp Node entry script and the PATH searched for it.

    The shared ladder with this adapter's parameters; ``PI_ACP_BIN`` is the
    override.
    """
    return launch_mod._resolve_node_adapter_argv(
        bin_name=PI_ACP_BIN,
        override_env=_ENV_PI_ACP_BIN,
        vendored_entry=lambda: launch_mod._vendored_adapter_entry(
            _PI_ACP_PKG_ENTRY, _PI_ACP_DEP_MARKER
        ),
        package_entry=_PI_ACP_PKG_ENTRY,
    )


def _resolve_pi_bin() -> tuple[str | None, str]:
    """Find the ``pi`` agent executable and the PATH searched for it.

    The plain-binary ladder (``acp.launch._resolve_self_served_bin``'s shape). The override rung
    is the ADAPTER'S variable: an operator who told pi-acp which ``pi`` to run has
    made the choice this resolver exists to honour, and the gate launcher execs
    exactly that binary -- so setting the variable on the child to the launcher
    does not lose the operator's choice, it wraps it.
    """
    # Read through the client at call time: its unit tests rebind
    # ``kiro_crew.acp.client.subprocess_mod`` under ``_mise_which``, and the client's
    # ``augmented_path`` for the directories searched.
    from kiro_crew.acp.client import _mise_which, augmented_path

    search_path = augmented_path(os.environ.get("PATH", ""))

    override = os.environ.get(_ENV_PI_ACP_PI_COMMAND)
    if override:
        if platform_compat.is_executable_file(override):
            return launch_mod._absolute_exe(override), search_path
        on_path = shutil.which(override, path=search_path)
        if on_path:
            return launch_mod._absolute_exe(on_path), search_path

    mise_resolved = _mise_which(PI_BIN)
    if mise_resolved:
        return mise_resolved, search_path

    on_path = shutil.which(PI_BIN, path=search_path)
    if on_path:
        return launch_mod._absolute_exe(on_path), search_path

    return None, search_path


def _pi_installed_version(pi_bin: str) -> tuple[tuple[int, ...], str] | None:
    """``(version, npm package name)`` of the pi install *pi_bin* runs, or ``None``.

    Read from the npm package's own ``package.json`` (:func:`_pi_manifest`) rather
    than by running ``pi --version``: a few small file reads instead of a second
    child process on every spawn. A manifest without a readable version, or
    with a number of more than nine digits in it, answers ``None``, and the caller
    lets that through.

    Blocking (reads files); callers run it off the loop.
    """
    data = _pi_manifest(pi_bin)
    if data is None:
        return None
    match = re.match(r"(\d+)\.(\d+)\.(\d+)", str(data.get("version") or ""))
    if not match or any(len(part) > 9 for part in match.groups()):
        return None
    return tuple(int(part) for part in match.groups()), str(data["name"])


def _pi_node_floor(pi_bin: str) -> tuple[int, int, int] | None:
    """The oldest Node.js *pi_bin*'s package admits, or ``None`` when unknown.

    From ``engines.node`` in pi's own manifest, so the floor moves with pi's
    releases (every release from ``PI_MIN_VERSION`` to 1.4.0 declares
    ``>=22.19.0``). No manifest, or no range this can read, answers ``None``: no
    floor is guessed, and the gate read-back decides as before.

    Blocking (reads files); callers run it off the loop.
    """
    data = _pi_manifest(pi_bin)
    engines = data.get("engines") if data is not None else None
    return node_engine_floor(engines.get("node") if isinstance(engines, dict) else None)


def _pi_probe_wrap(
    sandbox_mode: str, hidden: tuple[str, ...], expose: tuple[str, ...]
) -> ProbeWrap:
    """Confine a Node probe child in the session's sandbox, with its credential mask.

    The same wrap the gate read-back gets (``wrap_argv`` with *hidden* and
    *expose*), because the probe runs a Node off the session's PATH in the agent's
    own directory, where a version-manager shim reads that directory's config. The
    launcher file the wrap writes is removed once the child has exited.
    """

    @contextmanager
    def _wrapped(argv: list[str]) -> Iterator[list[str]]:
        wrapped, cleanup = wrap_argv(
            argv,
            mode=sandbox_mode,
            strip_python_env=True,
            extra_hidden_dirs=hidden,
            extra_expose_files=expose,
        )
        try:
            yield wrapped
        finally:
            if cleanup:
                launch_mod._unlink_readback_launcher(cleanup)

    return _wrapped


def _pi_node_choice(session: ProcessSession, pi_bin: str, wrap: ProbeWrap) -> PiNodeChoice:
    """How the gate launcher runs *pi_bin* so the Node under it meets pi's floor.

    Searched on the PATH the pi child inherits: the session's environment with the
    same augmentation (:func:`kiro_crew.env.augmented_path`) the read-back's
    environment gets in :func:`_verify_pi_gate`. Each ``node --version`` runs under
    *wrap* (:func:`_pi_probe_wrap`). Blocking (file reads, short children); callers
    run it off the loop.
    """
    env = {**os.environ, **session._agent_env_for_spawn(), **session._extra_env}
    # Windows reads no floor: there the choice only names the Node by full path.
    floor = (0, 0, 0) if platform_compat.IS_WINDOWS else _pi_node_floor(pi_bin)
    if floor is None:
        return PiNodeChoice()
    return choose_pi_node(
        pi_bin,
        floor,
        env_mod.augmented_path(env.get("PATH", "")),
        cwd=session._spawn_work_dir,
        wrap=wrap,
        pathext=env.get("PATHEXT", ""),
    )


def _pi_manifest(pi_bin: str) -> dict | None:
    """The parsed ``package.json`` of the pi install *pi_bin* runs, or ``None``.

    On POSIX the npm bin link resolves into the package, so the manifest is a few
    directories above it. On Windows the bin is a ``pi.cmd`` shim: a global one
    sits in the npm prefix, with the package under that directory's
    ``node_modules``, and a project-local one sits in ``node_modules/.bin``,
    beside the package. A Volta shim runs the package Volta keeps beside its
    ``bin`` folder (:func:`~kiro_crew.acp.launch._volta_package_manifests`). Only
    a manifest carrying one of pi's own package names counts. Anything else (a
    wrapper script, a standalone build) answers ``None``.

    Blocking (reads files); callers run it off the loop.
    """
    try:
        here = Path(os.path.realpath(pi_bin)).parent
    except (OSError, ValueError):
        return None
    shim_roots = [here / "node_modules"]
    if here.name == ".bin":
        shim_roots.append(here.parent)
    candidates = [
        root / name / "package.json" for root in shim_roots for name in _PI_NPM_PACKAGE_NAMES
    ]
    for name in _PI_NPM_PACKAGE_NAMES:
        candidates += launch_mod._volta_package_manifests(pi_bin, name)
    for directory in [here, *here.parents][:_PI_MANIFEST_SEARCH_DEPTH]:
        candidates.append(directory / "package.json")
    for manifest in candidates:
        try:
            data = json.loads(manifest.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if not isinstance(data, dict) or data.get("name") not in _PI_NPM_PACKAGE_NAMES:
            continue
        return data
    return None


def pi_min_version() -> tuple[int, int, int]:
    return PI_WINDOWS_MIN_VERSION if platform_compat.IS_WINDOWS else PI_MIN_VERSION


def _pi_version_issue(pi_bin: str, *, adapter: bool = True) -> str:
    """Why *pi_bin* is too old for the adapter, or ``""`` when it is not known to be.

    Without the *adapter* on the host, the update installs it too (``PI_INSTALL_COMMAND``).
    Blocking (see :func:`_pi_installed_version`); callers run it off the loop.
    """
    minimum = pi_min_version()
    installed = _pi_installed_version(pi_bin)
    if installed is None or installed[0] >= minimum:
        return ""
    version, package = installed
    found = ".".join(str(part) for part in version)
    floor = ".".join(str(part) for part in minimum)
    # The two names both install a ``pi`` bin, so npm refuses the new one while
    # the old one is still there ("File exists"). Removing it comes first.
    remove = f"'npm rm -g {package}', then " if package != PI_NPM_PKG else ""
    install = f"npm i -g {PI_NPM_PKG}" if adapter else PI_INSTALL_COMMAND
    return (
        f"{PI_BIN} {found} at {pi_bin} is too old for the {PI_ACP_BIN} adapter, which "
        f"needs {PI_BIN} {floor} or newer: on older releases a chat fails or never answers. "
        f"Update it: run {remove}'{install}', then start a new chat."
    )


def pi_gate_extension_path() -> str:
    """The absolute path of the gate extension Kiro Crew ships for pi.

    Package data beside :mod:`kiro_crew.agent_sdk`, resolved from that package's
    own location so a wheel install and a source checkout name the same file the
    same way. Returned as a string because it is handed to a shell launcher and
    compared byte-for-byte against what the harness reports back.
    """
    return str(
        Path(agent_sdk.__file__).resolve().parent
        / "gate_extensions"
        / "pi"
        / "kiro_crew_tool_gate.ts"
    )


def _pi_gate_artifact_dir() -> str:
    """Create the owner-only pi gate artifact directory, or refuse the session.

    The launcher and sealed extension are the compensating control that makes this
    harness enforced. They therefore live in a dedicated directory containing no
    credentials, under a real owner-only leaf that cannot fall back to a shared
    temporary directory. Symlinks and Windows junctions are refused because either
    can redirect writes into an agent-chosen location. Blocking (creates and validates
    the directory); callers run it off the loop.

    This is where the leaf is materialized and where its no-follow check lives, rather
    than on ``sandbox``'s shared sealable-ceiling lists, because that walk runs on every
    Linux spawn whatever the backend is: an entry there would let this adapter's
    directory refuse an unrelated session. Every pi spawn reaches this function before
    the sandbox is built, so the read-only seal still finds a directory to bind.
    """
    lexical_home = os.path.abspath(os.path.normpath(str(config_dir())))
    expected = os.path.join(lexical_home, "pi-gate")
    canonical_expected = os.path.join(os.path.realpath(lexical_home), "pi-gate")
    try:
        os.makedirs(expected, mode=0o700, exist_ok=True)
        info = os.lstat(expected)
        if not stat.S_ISDIR(info.st_mode) or platform_compat.is_link_or_junction(expected):
            raise OSError("path is not a real directory")
        if not platform_compat.IS_WINDOWS:
            os.chmod(expected, 0o700)  # nosemgrep: python.lang.security.audit.insecure-file-permissions.insecure-file-permissions  # noqa: E501  # fmt: skip
            info = os.stat(expected)
        resolved = os.path.realpath(expected)
    except OSError as exc:
        raise AcpToolGateUnroutable(
            f"{acp_tool_gate.label_for(ACP_BACKEND_PI)} routes tool calls through a gate "
            "extension Kiro Crew seals into its own artifact directory, but that "
            f"directory could not be created or secured ({expected}: {exc}). Fix the "
            "permissions or free space under the Kiro Crew config directory to select "
            "this harness."
        ) from exc
    owner_only = platform_compat.IS_WINDOWS or stat.S_IMODE(info.st_mode) == 0o700
    if resolved != canonical_expected or not owner_only:
        raise AcpToolGateUnroutable(
            f"{acp_tool_gate.label_for(ACP_BACKEND_PI)} routes tool calls through a gate "
            "extension Kiro Crew seals into its own artifact directory, but that "
            f"directory is not a real owner-only leaf ({expected}). Fix its permissions "
            "to select this harness."
        )
    return expected


def _pi_gate_extension_bytes(payload: bytes) -> bytes:
    """*payload* in the one form the digest is pinned over: LF line endings.

    Read in binary and normalized here rather than trusted as it arrived, so the
    verified bytes -- and the sealed copy the harness loads -- are the same on a
    checkout that rewrote the file CRLF as on one that did not. Only ``\\r\\n``
    is folded; any other byte difference is a real difference and fails the digest.
    """
    return payload.replace(b"\r\n", b"\n")


def _seal_pi_gate_extension() -> str:
    """Verify the shipped extension and return the path of a sealed copy to load.

    Reads the packaged file, refuses unless its SHA-256 is
    :data:`PI_GATE_EXTENSION_SHA256`, and writes the verified bytes to a read-only
    file in the owner-only pi gate artifact directory -- the directory the agent's
    file tools are fenced from and every sandbox tier exposes for exec. The copy is
    rewritten whenever its bytes differ from the verified ones, so a copy touched
    between spawns is replaced rather than loaded. Cached per process and inputs
    like the launcher.

    Blocking (reads and may write a file); callers run it off the loop.
    """
    return _seal_gate_extension(
        pi_gate_extension_path(),
        PI_GATE_EXTENSION_SHA256,
        artifact_dir=_pi_gate_artifact_dir(),
        sealed_name=f"kirocrew_pi_gate_{os.getpid()}.ts",
        stage_prefix=f"kirocrew_pi_gate_{os.getpid()}_",
        label="pi gate extension",
    )


def _seal_gate_extension(
    source: str,
    pinned_digest: str,
    *,
    artifact_dir: str,
    sealed_name: str,
    stage_prefix: str,
    label: str,
) -> str:
    """Verify one shipped gate file against its pinned digest and publish a sealed copy.

    The one seal for both gate-extension harnesses: read the packaged bytes, bring
    them to the LF form the digest is pinned over (:func:`_pi_gate_extension_bytes`),
    refuse on any mismatch, and publish them read-only into *artifact_dir* -- the
    owner-only gate artifact directory each writer resolves through the strict
    :func:`_pi_gate_artifact_dir` -- as *sealed_name* through
    :func:`_publish_gate_artifact`. *label* names the file in the refusal, which is
    the same refusal for a file that cannot be read as for one with the wrong bytes:
    no gate this build shipped, no session. Blocking; callers run it off the loop.
    """
    try:
        with open(source, "rb") as fh:
            payload = _pi_gate_extension_bytes(fh.read())
    except OSError as exc:
        raise PiGateExtensionTampered(
            f"the {label} at {source} cannot be read ({exc}); a session cannot "
            "start on a gate whose code this build did not ship. Reinstall Kiro Crew."
        ) from exc
    digest = hashlib.sha256(payload).hexdigest()
    if digest != pinned_digest:
        raise PiGateExtensionTampered(
            f"the {label} at {source} does not match the digest this build "
            f"pinned ({digest[:12]}… vs {pinned_digest[:12]}…); a session "
            "cannot start on a gate whose code this build did not ship. Reinstall Kiro Crew."
        )
    return _publish_gate_artifact(artifact_dir, sealed_name, payload, stage_prefix=stage_prefix)


def _publish_gate_artifact(
    artifact_dir: str, name: str, payload: bytes, *, stage_prefix: str
) -> str:
    """Land *payload* as the read-only file *name* in *artifact_dir*; return its path.

    The write-if-changed tail every gate-artifact writer shares: a file already
    holding exactly these bytes is returned as is (the artifacts are written once
    per gateway process and reused by every later spawn), otherwise the bytes are
    staged under *stage_prefix* in the same directory, made read-only where the
    mode means something (``chmod`` is inert on Windows, where the directory's
    owner-only DACL is the seal), and moved into place atomically. A failed stage is
    removed rather than left for the sweep. *stage_prefix* is caller-named because
    the leaf sweep (``sandbox._PI_GATE_DIR_ARTIFACTS``) reclaims by family, and each
    writer's stage spelling is registered there.
    """
    target = os.path.join(artifact_dir, name)
    try:
        with open(target, "rb") as fh:
            if fh.read() == payload:
                return target
    except OSError:
        pass
    fd, tmp = tempfile.mkstemp(dir=artifact_dir, prefix=stage_prefix, suffix=".tmp")
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(payload)
        if not platform_compat.IS_WINDOWS:
            os.chmod(tmp, 0o400)
        replace_with_retry(tmp, target)
    except OSError:
        with suppress(OSError):
            os.remove(tmp)
        raise
    return target


def _pi_cmd_literal(path: str) -> str:
    """*path* as literal text inside a quoted ``.cmd`` token.

    ``cmd.exe`` expands ``%NAME%`` in a batch file even inside quotes, so ``%``
    doubles. A double quote or a newline cannot be expressed there at all and is
    refused (the rule of ``pod/windows.py`` ``_cmd_literal``).

    shortcut: the launcher's own path is not covered -- ``cmd.exe /c`` expands a
    defined ``%NAME%`` in it before the batch runs; upgrade if a data home needs one.
    """
    if '"' in path or "\r" in path or "\n" in path:
        raise AcpError(
            f"the pi gate launcher cannot name {path!r}: it holds a double quote or a "
            "newline, which cmd.exe cannot express in a batch file. Point "
            "KIROCREW_HOME and the pi install at paths without them."
        )
    return path.replace("%", "%%")


def _pi_gate_launcher_body(pi_bin: str, extension_path: str, program: tuple[str, ...] = ()) -> str:
    """The launcher pi-acp is told to run in place of ``pi``.

    It forwards every argument the adapter passes and appends the extension flag,
    so the harness process is the one the adapter meant to start plus Crew's gate.
    A shell script on POSIX; a ``.cmd`` on Windows, where the adapter itself uses a
    shell for exactly that extension. *program*, when given, is what runs in place
    of *pi_bin* -- ``(node, pi's script)``, when pi's shebang would find a Node below
    pi's floor or *pi_bin* is npm's Windows shim
    (:func:`~kiro_crew.acp.harness.pi_node.choose_pi_node`). The ``.cmd`` takes that
    Node from ``KIROCREW_PI_NODE``, and first changes into the folder
    ``KIROCREW_PI_LAUNCH_DIR`` names, when the environment sets one
    (:func:`_pi_launch_dir`).
    """
    if platform_compat.IS_WINDOWS:
        run = f'"{_pi_cmd_literal(program[-1] if program else pi_bin)}"'
        if program:
            run = f'"%{_ENV_PI_NODE}%" {run}'
        ext_lit = _pi_cmd_literal(extension_path)
        cd = f'if defined {_ENV_PI_LAUNCH_DIR} cd /d "%{_ENV_PI_LAUNCH_DIR}%"\r\n'
        return f'@echo off\r\n{cd}{run} %* {_PI_EXTENSION_FLAG} "{ext_lit}"\r\n'
    run = " ".join(shlex.quote(part) for part in (program or (pi_bin,)))
    return f'#!/bin/sh\nexec {run} "$@" {_PI_EXTENSION_FLAG} {shlex.quote(extension_path)}\n'


def _pi_launch_dir(work_dir: str) -> str:
    """The drive-letter spelling of a network (UNC) *work_dir*, or ``""``.

    Windows only. A drive letter of this logon session already linked to the
    network name the folder lies under names the same folder over the same
    connection, so the launcher starts pi there and nothing is mapped. With no such
    letter pi starts where cmd.exe falls back to, as before.

    Blocking (reads the drive table); callers run it off the loop.
    """
    if not platform_compat.IS_WINDOWS:
        return ""
    from kiro_crew.dashboard.chat_folders_paths import _drive_spelling

    return _drive_spelling(work_dir) or ""


def _pi_gate_launcher_encoding() -> str:
    """The codec the launcher's interpreter reads it with.

    ``cmd.exe`` decodes a ``.cmd`` in the console code page, which is the system
    OEM page (Python's ``oem`` codec) unless something ran ``chcp`` -- the same
    rule ``pod/windows.py`` applies to its Task Scheduler wrapper and the PPTX
    Maker ``pdftoppm.cmd`` launcher follows. ``/bin/sh`` passes the bytes through,
    and UTF-8 is what the POSIX path bytes are.
    """
    return "oem" if platform_compat.IS_WINDOWS else "utf-8"


def _ensure_pi_gate_launcher(
    pi_bin: str, extension_path: str, program: tuple[str, ...] = ()
) -> str:
    """Write (once per process and inputs) the launcher and return its path.

    Lives in the owner-only pi gate artifact directory, which the sandbox exposes
    read-only because the child has to exec this launcher and read the sealed gate
    extension. Written under a unique ``mkstemp`` name
    that is published to the cache only after the write and the mode change have
    finished, so a concurrent spawn never reads a half-written file, and cached so
    N sessions share one launcher rather than leaving N files behind.

    Blocking (writes a file); callers run it off the loop.
    """
    key = (pi_bin, extension_path, program)
    cached = _pi_gate_launcher_cache.get(key)
    if cached and os.path.isfile(cached):
        return cached
    encoding = _pi_gate_launcher_encoding()
    try:
        # Strict: a path character outside the page would be read back by the
        # shell as different bytes, and the launcher would name a path that does
        # not exist. Bytes, so the body's own line endings are written exactly.
        payload = _pi_gate_launcher_body(pi_bin, extension_path, program).encode(encoding)
    except UnicodeEncodeError as exc:
        # Refused before any file exists: every launcher is a fresh mkstemp name,
        # cached only once written, so there is no earlier launcher to remove.
        raise AcpError(
            f"the pi gate launcher cannot be written in {encoding}, the encoding its "
            f"shell reads it in: {pi_bin} or {extension_path} holds a character that "
            "encoding cannot represent. Point KIROCREW_HOME and the pi install at "
            "paths it can spell."
        ) from exc
    artifact_dir = _pi_gate_artifact_dir()
    suffix = ".cmd" if platform_compat.IS_WINDOWS else ".sh"
    fd, tmp = tempfile.mkstemp(
        dir=artifact_dir, prefix=f"kirocrew_pi_gate_{os.getpid()}_", suffix=suffix
    )
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(payload)
        if not platform_compat.IS_WINDOWS:
            os.chmod(tmp, 0o700)  # nosemgrep: python.lang.security.audit.insecure-file-permissions.insecure-file-permissions  # noqa: E501  # fmt: skip
    except OSError:
        with suppress(OSError):
            os.remove(tmp)
        raise
    _pi_gate_launcher_cache[key] = tmp
    return tmp


def _pi_acp_pairs(pairs: object) -> dict[str, str] | None:
    """An ACP ``[{name, value}]`` list as pi's ``{name: value}`` map, or ``None``.

    ``None`` when a value would be READ by pi rather than passed: pi expands
    ``${NAME}`` in an ``env``/``headers`` value and runs a value starting with
    ``!`` as a command. Every other harness hands the value to the server as
    written, so an element carrying either is left out rather than given a
    different meaning here.
    """
    out: dict[str, str] = {}
    for pair in pairs if isinstance(pairs, list) else ():
        if not isinstance(pair, dict):
            continue
        name, value = pair.get("name"), pair.get("value")
        if not isinstance(name, str) or not isinstance(value, str):
            continue
        if "${" in value or value.startswith("!"):
            return None
        out[name] = value
    return out


def _pi_mcp_server_config(element: dict) -> dict | None:
    """One ACP ``mcpServers`` element as a pi ``mcpServers`` entry, or ``None``.

    ``exposure: "direct"`` declares the server's tools to the model the way every
    other harness's array does; pi's default would reach them only from codemode.
    An ``sse`` element is left out: pi rejects that transport.
    """
    if element.get("type") == "sse":
        return None
    url = element.get("url")
    if isinstance(url, str) and url:
        headers = _pi_acp_pairs(element.get("headers"))
        if headers is None:
            return None
        return {"url": url, "headers": headers, "exposure": "direct"}
    command = element.get("command")
    if not isinstance(command, str) or not command:
        return None
    args = element.get("args")
    env = _pi_acp_pairs(element.get("env"))
    if env is None:
        return None
    return {
        "command": command,
        "args": [a for a in args if isinstance(a, str)] if isinstance(args, list) else [],
        "env": env,
        "exposure": "direct",
    }


def _pi_hidden_tool_exposure(tools: list[str]) -> dict[str, str] | None:
    """pi ``toolExposure`` hiding each of *tools*, or ``None`` when one has no pi spelling.

    *tools* are a server's switched-off ``disabledTools`` entries. pi reads a
    ``toolExposure`` key as an exact server tool name, or as a pattern where ``*``
    matches any characters, and a ``hidden`` tool is registered but neither declared
    to the model nor callable. A kiro-cli entry without a wildcard is an exact name;
    a ``{a,b}`` group expands to one key per branch (:func:`kas_globs`). pi has no
    ``?`` and no class, so such an entry cannot be carried and the caller withholds
    the server whole.
    """
    out: dict[str, str] = {}
    for tool in tools:
        globs = kas_globs(tool)
        if globs is None or "?" in tool:
            return None
        out.update((glob, "hidden") for glob in globs)
    return out


def pi_unhideable_servers(switched_off: Collection[tuple[str, str]]) -> frozenset[str]:
    """The servers of *switched_off* with an entry pi has no spelling to hide.

    The handoff leaves each one out whole (:func:`pi_mcp_handoff_payload`), so the array
    it is written from does not mount it either.
    """
    return frozenset(
        server for server, tool in switched_off if _pi_hidden_tool_exposure([tool]) is None
    )


def pi_spec_servers(agent: str) -> list[dict[str, Any]]:
    """The servers *agent*'s spec puts in any pi session, for a check with no session.

    What ``AcpClient._broker_only_spec_mounts`` keeps of the same translation: a server
    pi cannot narrow is left out whole, and so is one that acts for a single session,
    which only a member mount can carry. Of those, only one the handoff takes
    (:func:`_pi_refusal`) is mounted, judged with Crew's relay in front as at a start.
    """
    from kiro_crew.acp.mcp_relay_launch import relay_elements
    from kiro_crew.acp.session_mcp import session_mcp_projection
    from kiro_crew.providers.mirrors.identity import identity_bound_crew_servers

    projection = session_mcp_projection(agent)
    left_out = pi_unhideable_servers(projection.disabled_tools) | identity_bound_crew_servers()
    sent = relay_elements(projection.servers, backend=ACP_BACKEND_PI)
    return [e for e in sent if e.get("name") not in left_out and _pi_refusal(e) is None]


def _pi_refusal(element: dict[str, Any]) -> str | None:
    """Why pi mounts no server for *element* (a ``WITHHELD_*`` code), or ``None``."""
    name = element.get("name")
    if not isinstance(name, str) or not _PI_MCP_SERVER_NAME_RE.fullmatch(name):
        return WITHHELD_NAME_REFUSED
    return WITHHELD_TRANSPORT_REFUSED if _pi_mcp_server_config(element) is None else None


def new_pi_mcp_handoff_key() -> bytes:
    """A fresh AES-256-GCM key for one spawn's handoff file."""
    return os.urandom(32)


def pi_mcp_handoff_payload(
    elements: list,
    nonce: str,
    key: bytes,
    *,
    withheld_out: dict[str, str] | None = None,
    switched_off: frozenset[tuple[str, str]] = frozenset(),
) -> tuple[bytes, tuple[str, ...]]:
    """The handoff file's bytes for *elements*, and the names it carries.

    *elements* is the array Crew composes for this session's ``session/new``, the
    same list every array harness is handed on the wire. pi-acp stores that array
    and never gives it to pi, so the gate extension reads this file instead and
    registers each entry with pi's built-in MCP support.

    The servers are SEALED with *key* (AES-256-GCM, the nonce as associated data).
    The file sits in the pi-gate leaf every pi and DeepSeek child can read, and an
    element's ``env`` carries a member session's identity and an operator's own
    server credentials; the key travels only in THIS spawn's environment
    (``KIROCREW_PI_MCP_KEY``), so a sibling session that reads the file reads
    ciphertext. The extension accepts only a file whose nonce is the one in its own
    environment and whose seal opens under its own key.

    *withheld_out* receives ``{server: reason code}`` for each named element left
    out (``McpSessionReport.record_withheld``): the wire array still carries it.

    *switched_off* is the session's ``(server, tool)`` pairs from
    ``session_mcp_disabled_tools``. Each such server is handed over with those tools
    ``hidden`` in its ``toolExposure`` (:func:`_pi_hidden_tool_exposure`), or left
    out whole when an entry has no pi spelling.
    """
    hidden: dict[str, list[str]] = {}
    for server, tool in sorted(switched_off):
        hidden.setdefault(server, []).append(tool)
    servers: dict[str, dict] = {}
    held: dict[str, str] = {}
    for element in elements:
        if not isinstance(element, dict):
            continue
        name = element.get("name")
        refusal = _pi_refusal(element)
        config = _pi_mcp_server_config(element)
        if refusal is not None or config is None or not isinstance(name, str):
            logger.warning(
                "pi: MCP server %r has a name pi refuses, or a transport or an env/header "
                "value pi would reinterpret; it is not mounted",
                name,
            )
            if isinstance(name, str) and refusal is not None:
                held.setdefault(name, refusal)
            continue
        if name in hidden:
            exposure = _pi_hidden_tool_exposure(hidden[name])
            if exposure is None:
                logger.warning(
                    "pi: MCP server %r has a switched-off tool pattern pi cannot match "
                    "(only * is carried); it is not mounted",
                    name,
                )
                held.setdefault(name, WITHHELD_TOOL_LIMIT)
                continue
            config = {**config, "toolExposure": exposure}
        servers.setdefault(name, config)
    if withheld_out is not None:
        withheld_out.update((name, code) for name, code in held.items() if name not in servers)
    # Imported here, as the vault does: a module-level import would make every pi
    # import depend on the crypto library's load.
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM

    # pi lists a directly declared server's MCP instructions nowhere in the prompt,
    # so the extension appends them itself: Crew's own servers' text, by name.
    from kiro_crew.mcp_instructions import BY_SERVER

    instructions = {name: BY_SERVER[name] for name in servers if name in BY_SERVER}
    iv = os.urandom(12)
    plaintext = json.dumps(
        {"servers": servers, "instructions": instructions}, sort_keys=True
    ).encode("utf-8")
    sealed = AESGCM(key).encrypt(iv, plaintext, nonce.encode("utf-8"))
    body = {
        _PI_MCP_HANDOFF_MARKER: 1,
        "nonce": nonce,
        "iv": base64.b64encode(iv).decode("ascii"),
        "sealed": base64.b64encode(sealed).decode("ascii"),
    }
    return json.dumps(body, sort_keys=True).encode("utf-8"), tuple(servers)


def _pi_mcp_handoff_name(nonce: str) -> str:
    """The handoff file's name: the pi gate family, the owner's pid, the nonce."""
    return f"kirocrew_pi_gate_{os.getpid()}_mcp_{nonce}.json"


def publish_pi_mcp_handoff(nonce: str, payload: bytes) -> str:
    """Write the handoff file, owner-only, into the pi gate artifact directory.

    The directory is the owner-only leaf the launcher and sealed extension live in,
    which the sandbox exposes to the child read-only; the file itself is ``0400``.
    Republished before each ``session/new`` or ``session/load``, because pi-acp
    starts a pi process on either and the extension removes the file after reading
    it where it can. Blocking; callers run it off the loop.
    """
    _retry_held_pi_mcp_handoffs()
    return _publish_gate_artifact(
        _pi_gate_artifact_dir(),
        _pi_mcp_handoff_name(nonce),
        payload,
        stage_prefix=f"kirocrew_pi_gate_{os.getpid()}_",
    )


def discard_pi_mcp_handoff(path: str) -> None:
    """Remove the handoff file; absent already is the same outcome. Blocking.

    A Windows sharing violation is retried for about three seconds, then raised.
    """
    if not path:
        return
    try:
        with suppress(FileNotFoundError):
            platform_compat.remove_with_retry(path, retry_hint="", file_only=True, log_path=False)
    except OSError as exc:
        error = OSError(exc.errno, "could not remove the pi MCP handoff file")
    else:
        return
    raise error


def reset_pi_mcp_handoff(path: str) -> None:
    _retry_held_pi_mcp_handoffs()
    try:
        os.remove(path)
    except FileNotFoundError:
        pass
    except OSError as exc:
        logger.warning("could not remove the pi MCP handoff file (errno %s)", exc.errno)
        with _HELD_MCP_HANDOFFS_LOCK:
            _HELD_MCP_HANDOFFS[path] = None


def _retry_held_pi_mcp_handoffs() -> None:
    with _HELD_MCP_HANDOFFS_LOCK:
        held = tuple(_HELD_MCP_HANDOFFS)
    for path in held:
        try:
            os.remove(path)
        except FileNotFoundError:
            pass
        except OSError as exc:
            logger.warning("could not remove the pi MCP handoff file (errno %s)", exc.errno)
            continue
        with _HELD_MCP_HANDOFFS_LOCK:
            _HELD_MCP_HANDOFFS.pop(path, None)


def _pi_readback_remedy() -> str:
    """What an operator does when the harness's command registry cannot be read."""
    return (
        f"Run '{PI_BIN} {' '.join(_PI_RPC_ARGS)}' in the session's working directory "
        'and send it {"type": "get_commands"} on stdin to see what fails, and '
        f"reinstall with '{PI_INSTALL_COMMAND}' if the agent itself is broken."
    )


def _same_file_spelling(path: str) -> str:
    """One spelling per file: symlinks resolved, case folded where the OS does."""
    return os.path.normcase(os.path.realpath(path))


def _same_file_spelling_all(commands: object) -> object:
    """*commands* with every ``sourceInfo.path`` in :func:`_same_file_spelling`.

    Shape-preserving: anything that is not a list of dicts with a string path is
    returned as it came, so the decision module still sees -- and refuses -- an
    unparseable registry as such.
    """
    if not isinstance(commands, list):
        return commands
    out: list = []
    for entry in commands:
        if isinstance(entry, dict):
            info = entry.get("sourceInfo")
            if isinstance(info, dict):
                path = info.get("path")
                if isinstance(path, str) and path:
                    entry = {**entry, "sourceInfo": {**info, "path": _same_file_spelling(path)}}
        out.append(entry)
    return out


def _pi_commands_from_readback(stdout: str) -> object:
    """The ``commands`` list out of pi's ``get_commands`` response, or ``None``.

    pi writes one JSON object per line and other extensions may write UI requests
    before the response, so the lines are scanned for the one answering Crew's
    request id rather than the first parsed.
    """
    want = _PI_READBACK_REQUEST["id"]
    for line in stdout.splitlines():
        frame = parse_json_object_line(line)
        if frame is None or frame.get("id") != want:
            continue
        if frame.get("type") != "response" or frame.get("success") is not True:
            return None
        data = frame.get("data")
        commands = data.get("commands") if isinstance(data, dict) else None
        return commands if isinstance(commands, list) else None
    return None


def _verify_pi_gate(
    session: ProcessSession,
    backend: str,
    argv: list[str],
    extension_path: str,
    *,
    worker: bool = False,
    launch_dir: str = "",
    node: str = "",
) -> tuple[str, str]:
    """Ask the harness's own command registry whether Crew's gate extension loaded.

    The half that makes this routing VERIFIED. *argv* is the gate launcher plus
    the exact arguments the adapter passes, already sandbox-wrapped by the caller,
    so the process asked is the process the session will be served by. It is
    sent one ``get_commands`` request on stdin and its stdout is read for the
    answer; the extension's probe command must be listed AND sourced from
    *extension_path*, the file Crew shipped. pi exits when stdin closes, so the
    child is short-lived by construction and the timeout is a backstop.

    What this does NOT establish is that the extension's confirm dialog reaches
    the client per call; that is the adapter's contract, and the frame corpus
    carries the observation of it.

    Returns ``("", "")`` when the gate is loaded, else the issue and the remedy
    that can clear it -- a harness problem (could not run, could not parse) gets
    the harness remedy, a registry that answers without the gate gets the
    gate's.

    Blocking (spawns a short-lived child); callers run it off the loop.
    """
    # The session's own credential repair and PATH augmentation, owned by the client
    # and read there at call time, so the read-back's environment is built by the
    # same bindings as the spawn's.
    from kiro_crew.acp.client import _resolve_spawn_env, augmented_path

    # The SAME environment the spawn builds, scrubbed the same way and for the same
    # reasons as the opencode read-back: the per-session overlay is applied because
    # pi reads its agent directory from the environment (``PI_CODING_AGENT_DIR``),
    # and the gateway's own secrets must not reach a foreign binary a few lines
    # ahead of the code that strips them.
    env = scrub_agent_subprocess_env(
        _resolve_spawn_env(
            {**os.environ, **session._agent_env_for_spawn(), **session._extra_env},
            kiro_api_key=False,
        )
    )
    env["PATH"] = augmented_path(env.get("PATH", ""))
    # Offline for the read-back only: pi's startup network work (update checks,
    # package refresh) has no bearing on which extensions loaded, and a probe
    # that waits on the network is a probe that can stall the spawn.
    env["PI_OFFLINE"] = "1"
    # A worker's read-back (*worker*) loads the gate as its session will, so pi's
    # built-in MCP support does not run here either.
    env.pop(_ENV_PI_MCP_GRANT_ONLY, None)
    if worker:
        env[_ENV_PI_MCP_GRANT_ONLY] = "1"
    # And starts pi in the folder its session will (*launch_dir*), under its Node (*node*).
    env.pop(_ENV_PI_LAUNCH_DIR, None)
    if launch_dir:
        env[_ENV_PI_LAUNCH_DIR] = launch_dir
    env.pop(_ENV_PI_NODE, None)
    if node:
        env[_ENV_PI_NODE] = node
    try:
        # In its own process group, so a timeout ends everything the probe started.
        completed = platform_compat.run_killing_tree_on_timeout(
            argv,
            cwd=session._spawn_work_dir,
            env=env,
            start_new_session=platform_compat.IS_POSIX,
            creationflags=platform_compat.CREATE_NEW_PROCESS_GROUP,
            input=json.dumps(_PI_READBACK_REQUEST) + "\n",
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=_PI_READBACK_TIMEOUT_S,
        )
    except (OSError, subprocess_mod.SubprocessError) as exc:
        return (
            f"the harness's command registry could not be read back ({exc})",
            _pi_readback_remedy(),
        )
    commands = _pi_commands_from_readback(completed.stdout)
    if commands is None:
        detail = f"exit {completed.returncode}" if completed.returncode != 0 else "no response"
        # WHICH fault the child hit. The launcher is /bin/sh exec'ing the resolved
        # harness binary, so its stderr is what separates an exec the OS refused
        # from a shebang that cannot be resolved -- a distinction the exit code
        # alone cannot carry.
        detail = launch_mod._readback_detail_with_diagnosis(detail, completed.stderr)
        return (
            f"the harness's command registry could not be read back ({detail})",
            _pi_readback_remedy(),
        )
    # Same FILE, not same string. pi reports the path it loaded from in its own
    # spelling -- Node's realpath through a symlinked install, a Windows drive
    # letter or 8.3 short form in another case -- and the decision module compares
    # strings without touching the filesystem (it may be called on the loop). So
    # both sides are brought to one spelling here, off the loop, and the sealed
    # copy is still the only file that passes.
    issue = acp_tool_gate.gate_extension_issue(
        backend, _same_file_spelling_all(commands), _same_file_spelling(extension_path)
    )
    if issue:
        return issue, acp_tool_gate.remediation_for(backend)
    return "", ""


class PiLaunch(ProcessAdapter):
    """pi: two components, and a gate extension Crew seals into it and reads back."""

    backend = ACP_BACKEND_PI

    def __init__(self) -> None:
        super().__init__()
        # The launcher the read-back verified, and the nonce its dialogs echo --
        # carried from the read-back to the child's environment.
        self._launcher = ""
        self._nonce = ""
        # The MCP handoff file this spawn published and the key that opens it, both
        # named on the child's environment and nowhere else.
        self._mcp_handoff = ""
        self._mcp_key = b""
        # The steer channel this launch minted; its key rides the child's environment.
        self._steer: PiSteerChannel | None = None
        self._session: ProcessSession | None = None
        self._worker = False
        # The folder the Windows launcher starts pi in (:func:`_pi_launch_dir`).
        self._launch_dir = ""
        # The Node it runs pi's script under, when that is npm's shim's.
        self._node = ""

    async def resolve_spawn(self, ctx: SpawnContext) -> SpawnPlan:
        """Refuse or mask, resolve both components, check pi's version, seal and verify the gate."""
        global _pi_acp_argv_cache, _pi_bin_cache  # noqa: PLW0603
        session = ctx.session
        assert session is not None, "pi is launched for one session"
        self._session = session
        from kiro_crew.template_mcp_additions import INSTALLER_MERGED_TEMPLATES

        crew_only = (MATE_WORKER_AGENT, MATE_CONDUCTOR_AGENT, *INSTALLER_MERGED_TEMPLATES)
        self._worker = ctx.agent in crew_only
        # The refuse-then-mask preflight every enforced host runs, keyed on the
        # routing rather than on this harness's identity, and FIRST: before the
        # binary lookups, so a host that refuses the session never names an install
        # command, and before the read-back below, which starts a child of this
        # harness.
        hidden = await launch_mod._run_preflight_bounded(
            launch_mod._sandbox_preflight, self.backend, ctx.sandbox_mode
        )
        expose = acp_tool_gate.adapter_expose_files(self.backend, hidden)
        # Two components, resolved separately because either can be absent on its
        # own and the not-found message must name the one that is.
        cached_pi_acp: tuple[list[str] | None, str] | object = _pi_acp_argv_cache
        gone = await asyncio.to_thread(launch_mod.resolution_gone, cached_pi_acp)
        if gone or cached_pi_acp is launch_mod._UNRESOLVED:
            # Both halves are fenced on the SAME generation: a clear is per harness
            # and pi keeps two caches under one id, so one bump has to cover both.
            epoch = launch_mod._resolution_epoch(self.backend)
            cached_pi_acp = found_acp = await asyncio.to_thread(_resolve_pi_acp_bin)
            if launch_mod._resolution_epoch(self.backend) == epoch and (found_acp[0] or not gone):
                _pi_acp_argv_cache = cached_pi_acp
        pi_acp_argv, pi_acp_search_path = (
            cached_pi_acp if isinstance(cached_pi_acp, tuple) else (None, "")
        )
        if not isinstance(pi_acp_argv, list) or not pi_acp_argv:
            raise AcpError(
                f"{PI_ACP_BIN} not found "
                f"({describe_search_path(pi_acp_search_path)}). Install both the "
                f"adapter and the agent with '{PI_INSTALL_COMMAND}', or set "
                f"{_ENV_PI_ACP_BIN} to the adapter's entry script. The '{PI_BIN}' "
                f"CLI alone does not serve ACP."
            )
        cached_pi: tuple[str | None, str] | object = _pi_bin_cache
        gone = await asyncio.to_thread(launch_mod.resolution_gone, cached_pi)
        if gone or cached_pi is launch_mod._UNRESOLVED:
            epoch_pi_bin = launch_mod._resolution_epoch(self.backend)
            cached_pi = found_pi = await asyncio.to_thread(_resolve_pi_bin)
            current = launch_mod._resolution_epoch(self.backend) == epoch_pi_bin
            if current and (found_pi[0] or not gone):
                _pi_bin_cache = cached_pi
        pi_bin, pi_search_path = cached_pi if isinstance(cached_pi, tuple) else (None, "")
        if not isinstance(pi_bin, str) or not pi_bin:
            raise AcpError(
                f"{PI_BIN} not found ({describe_search_path(pi_search_path)}). The "
                f"{PI_ACP_BIN} adapter is installed but the agent it spawns is not: "
                f"install it with 'npm i -g {PI_NPM_PKG}', or set "
                f"{_ENV_PI_ACP_PI_COMMAND} to the executable."
            )
        # Refused here, before any child starts, because a too-old pi is not
        # refused by anything later: the gate read-back passes on it, and then the
        # adapter either fails session/new with a bare "Unknown command" or waits
        # forever, so the chat spins with no cause named.
        pi_version_issue = await asyncio.to_thread(_pi_version_issue, pi_bin)
        if pi_version_issue:
            raise AcpError(pi_version_issue)
        argv = pi_acp_argv
        spawn_label = launch_mod._adapter_spawn_label(
            argv, PI_ACP_BIN, pkg_entry=_PI_ACP_PKG_ENTRY, override_env=_ENV_PI_ACP_BIN
        )
        # The Node pi's shebang would find, against pi's own engine floor. Refused
        # here rather than left to the read-back: a pi under too old a Node dies at
        # module load, and the read-back can name only an exit code. When a Node
        # that meets the floor is beside pi or later on the PATH, the launcher runs
        # pi under it instead. On Windows it names the Node npm's shim would look up
        # in the project folder first. After the preflight, because each ``node --version``
        # is a child in the agent's directory, confined by the same mask.
        node_choice = await asyncio.to_thread(
            _pi_node_choice, session, pi_bin, _pi_probe_wrap(ctx.sandbox_mode, hidden, expose)
        )
        if node_choice.issue:
            raise AcpError(node_choice.issue)
        if node_choice.argv:
            logger.info("pi: launching pi under %s, chosen by Kiro Crew", node_choice.argv[0])
        # The gate, and the READ-BACK that is what this harness's Routing member
        # promises. pi runs no gate of its own, so Crew's extension is loaded into
        # it through a launcher the adapter is told to run in place of ``pi``.
        # Verified against the pinned digest and copied into the run directory
        # first: the launcher names the COPY, and the read-back requires the probe
        # to be sourced from it, so a rewritten package file is refused here rather
        # than loaded. Off-loop: a file read and possibly a write.
        extension_path = await asyncio.to_thread(_seal_pi_gate_extension)
        self._nonce = uuid.uuid4().hex
        # The nonce the dispatch parser accepts gate envelopes under, recorded on
        # the session whose permission frames it vouches for.
        session._pi_gate_nonce = self._nonce
        # This launch's steer channel, bound to the same nonce and sealed in the same
        # directory as the extension that reads it (``acp.harness.pi_steer``).
        self._steer = new_pi_steer_channel(self._nonce, os.path.dirname(extension_path))
        session._pi_steer_channel = self._steer
        # Crew's MCP servers, handed to the extension through a file because the
        # adapter drops the session/new array. The SAME composition the wire
        # array is built from -- the member mounts, then the pooled broker stubs
        # -- so what the extension registers is what the session report lists. The
        # stubs go without the per-tool grant (``whole_server_stubs``): pi mounts a
        # server ``tools`` names whole, so a stub lists what a declared server lists.
        await session._prepare_session_mcp()
        elements = [
            *session._session_mcp_servers(),
            *whole_server_stubs(await asyncio.to_thread(session._pooled_mcp_servers)),
        ]
        self._mcp_key = new_pi_mcp_handoff_key()
        refused: dict[str, str] = {}
        payload, names = pi_mcp_handoff_payload(
            elements,
            self._nonce,
            self._mcp_key,
            withheld_out=refused,
            # The tools switched off for this session, read with the array above.
            switched_off=session._pi_switched_off_tools,
        )
        self._mcp_handoff = await asyncio.to_thread(publish_pi_mcp_handoff, self._nonce, payload)
        session._pi_mcp_handoff = (self._mcp_handoff, payload)
        # The names pi will spell its tools after: the permission path maps a pi
        # ``mcp__<server>__<tool>`` title back to the server Crew placed.
        session._pi_mcp_server_names = names
        # What it left out that the wire array still names, for the MCP report.
        session._pi_mcp_refused = tuple(refused.items())
        self._launcher = await asyncio.to_thread(
            _ensure_pi_gate_launcher, pi_bin, extension_path, node_choice.argv
        )
        self._launch_dir = await asyncio.to_thread(_pi_launch_dir, session._spawn_work_dir)
        self._node = node_choice.argv[0] if platform_compat.IS_WINDOWS and node_choice.argv else ""
        # Wrapped in the SAME sandbox with the SAME credential mask as the session
        # spawn, for the same reason the opencode read-back is: this child is the
        # agent itself, loading extensions out of the operator's own directories,
        # moments before the masked spawn.
        readback_argv, readback_cleanup = await launch_mod.wrap_harness_child(
            wrap_argv_async,
            self.backend,
            [self._launcher, *_PI_RPC_ARGS],
            mode=ctx.sandbox_mode,
            strip_python_env=True,
            extra_hidden_dirs=hidden,
            extra_expose_files=expose,
            _prepare=wrap_argv,
        )
        try:
            routing_issue, routing_remedy = await asyncio.to_thread(
                _verify_pi_gate,
                session,
                self.backend,
                readback_argv,
                extension_path,
                worker=self._worker,
                launch_dir=self._launch_dir,
                node=self._node,
            )
        finally:
            if readback_cleanup:
                await asyncio.to_thread(launch_mod._unlink_readback_launcher, readback_cleanup)
        if routing_issue:
            # Refused before the first prompt: without the extension loaded this
            # harness runs every tool call unasked, so a session that cannot
            # establish it is a session where none of Crew's tool controls run.
            try:
                acp_tool_gate.enforce_runtime_routing(
                    self.backend,
                    routing_issue,
                    remedy=routing_remedy,
                )
            except acp_tool_gate.ToolGateUnroutable as exc:
                raise AcpToolGateUnroutable(str(exc)) from None
        return SpawnPlan(
            argv=argv,
            spawn_label=spawn_label,
            stderr_label=spawn_label,
            extra_hidden_dirs=hidden,
            extra_expose_files=expose,
            wrap_child=functools.partial(launch_mod.wrap_harness_session, self.backend),
        )

    def session_mcp_servers(self, session: ProcessSession) -> list[dict[str, Any]]:
        """The pi session's own ``mcpServers`` entries, warmed by the spawn."""
        return session._pi_session_mcp_servers()

    def apply_spawn_env(self, env: dict[str, str], *, spawned_binary: str | None = None) -> None:
        """Point the adapter at the verified launcher, and hand pi its nonce.

        The launcher is applied unconditionally: an operator's own value for this
        variable was already honoured by :func:`_resolve_pi_bin` and is what the
        launcher execs. The nonce reaches the pi process through the adapter, which
        spawns it with its own environment; the extension echoes it in every dialog.
        The steer channel's stem and key ride the same route (``acp.harness.pi_steer``).
        """
        if self._launcher:
            env[_ENV_PI_ACP_PI_COMMAND] = self._launcher
            env[_ENV_PI_GATE_SESSION] = self._nonce
            # Scratch is allocated before this hook, but its env variables are
            # injected afterwards. An inherited env value names the parent's window.
            scratch = self._session.work_scratch_dir if self._session is not None else None
            receipt = registration_path(scratch, self._nonce)
            env.pop(REGISTRATION_ENV, None)
            if receipt is not None:
                env[REGISTRATION_ENV] = str(receipt)
            env.pop(_ENV_PI_MCP_WAIT_MS, None)
            env.pop(_ENV_PI_MCP_GRANT_ONLY, None)
            if self._worker:
                env[_ENV_PI_MCP_GRANT_ONLY] = "1"
            env.pop(_ENV_PI_LAUNCH_DIR, None)
            if self._launch_dir:
                env[_ENV_PI_LAUNCH_DIR] = self._launch_dir
            env.pop(_ENV_PI_NODE, None)
            if self._node:
                env[_ENV_PI_NODE] = self._node
            if self._mcp_handoff:
                env[_ENV_PI_MCP_HANDOFF] = self._mcp_handoff
                env[_ENV_PI_MCP_KEY] = self._mcp_key.hex()
                env[_ENV_PI_MCP_WAIT_MS] = str(PI_MCP_STARTUP_WAIT_MS)
            if self._steer is not None:
                env.update(self._steer.env())
