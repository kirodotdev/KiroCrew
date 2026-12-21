"""Doctor check: agent specs whose command/args/env paths no longer exist.

Agent spec JSONs in the shared kiro agents dir rot. A spec's ``mcpServers``
entry can point at paths that stop existing — a removed venv, a reaped
temporary checkout, a relocated tool. The symptom is silent and expensive:
every new session selecting that agent starts with its first-party MCP servers
dead (spawn fails on a nonexistent command), or resolves secrets against a dead
data home and surfaces ``internal_auth_mismatch``. Nothing names the dead path.

This module walks every agent spec JSON in :func:`kiro_agents_dir_path` and
stats every absolute ``command`` path, absolute path-like arg, and absolute
path-like env value. A missing env file under the live data home that the
server has not written yet is not reported (see :func:`_not_yet_written`).
Values that only LOOK like paths are screened out first — separator-joined
lists, the operands of flags that take an opaque identifier (see :data:`_IDENTIFIER_FLAGS`), every arg of the WSL launcher, whose paths
live inside a Linux distro (see :func:`_runs_in_wsl`), and the args a
``docker run`` or ``podman run`` hands its container, whose paths live inside
it (see :func:`_container_side_args`) — because a false
"dead path" on a healthy install turns the whole check red and teaches
operators to ignore it:

* **Managed specs** (the ones ``install_agent`` / ``rebuild_agent_config`` own,
  i.e. :data:`~kiro_crew.agent_files.OWNED_KIRO_AGENT_FILES`) with dead paths are
  repaired automatically via the existing rebuild path, then re-verified. A
  path that survives because the user's own MCP file sets it (the rebuild copies
  it as written, ``--clean`` included) is reported against that file, with the
  edit that clears it, rather than as a rebuild that failed.
* **Derived specs** (the side chat's ``<agent>--readonly.json``, which
  ``dashboard/side_readonly_spec`` writes on every side turn and stamps with its
  owner marker) are Kiro Crew's too, but the rebuild never writes them, so one
  with dead paths is REMOVED instead: the next side turn derives it again from
  the current install. Recognised by the marker alone, never by the
  ``--readonly`` name, so a user's own agent called that stays foreign.
* **Foreign specs** (other tools' agents sharing the directory) are report-only,
  naming the spec file, the server name, and the dead path. Kiro Crew never
  rewrites what it does not own.
* **Malformed / unreadable spec JSON** is reported, never crashing the whole
  check (fail-open per file).

Kept deliberately self-contained — one module, one public entry point
(:func:`check_dead_paths`) plus a thin doctor renderer
(:func:`doctor_dead_paths`) — so the doctor wiring is a single call and a
sibling change wiring another sweep into doctor rebases trivially.
"""

from __future__ import annotations

import logging
import ntpath
import os
from dataclasses import dataclass, field
from pathlib import Path

from kiro_crew import platform_compat, user_json
from kiro_crew.agent_files import OWNED_KIRO_AGENT_FILES
from kiro_crew.agent_spec_format import is_markdown_spec, iter_agent_spec_files
from kiro_crew.config.paths import kiro_agents_dir, peek_data_home
from kiro_crew.mcp_utils import mcp_server_alias
from kiro_crew.terminal_safe import _TERMINAL_CTRL_RE

logger = logging.getLogger(__name__)

# Import-time override hook mirroring ``agent.KIRO_AGENTS_DIR`` /
# ``cli_doctor.KIRO_AGENTS_DIR``: ``None`` means "resolve from the live data
# home"; tests patch this attribute directly. Never captured at import — a
# frozen path would defeat KIRO_HOME resolution and test isolation.
KIRO_AGENTS_DIR: Path | None = None


def kiro_agents_dir_path() -> Path:
    """Kiro agents directory, honoring the override hook, else the live home.

    Resolved live via :func:`kiro_crew.config.paths.kiro_agents_dir`, which
    honors ``KIRO_HOME``. ``config.paths`` is a stdlib-only leaf module, so it
    is imported at module scope (no config-plane import cost, no cycle).
    """
    if KIRO_AGENTS_DIR is not None:
        return KIRO_AGENTS_DIR
    return kiro_agents_dir()


@dataclass
class DeadPath:
    """One dead absolute path found inside an agent spec.

    ``where`` names the location within the spec (e.g. ``command``, ``args[0]``,
    ``env[KIROCREW_HOME]``) so a report points at exactly what to fix.
    """

    spec: str  # spec filename (e.g. "kirocrew.json")
    server: str  # mcpServers entry name, or "" when outside mcpServers
    where: str  # location within the entry (command / args[i] / env[KEY])
    path: str  # the dead absolute path
    # The user's MCP file that sets this value, for a managed spec's dead path
    # that survived the rebuild because the rebuild copies it from that file.
    source: Path | None = None


@dataclass
class SpecResult:
    """Per-spec outcome of the dead-path walk."""

    spec: str
    managed: bool
    dead: list[DeadPath] = field(default_factory=list)
    # Set when the file could not be read or parsed as a JSON object. The walk
    # is fail-open per file: an unreadable spec is reported, never fatal.
    unreadable: str | None = None
    # Set on a managed spec after a repair attempt: True if the rebuild cleared
    # every dead path, False if any survived. None when no repair was attempted.
    repaired: bool | None = None
    # A side-chat derived read-only spec, told by its owner marker. Never also
    # managed: the rebuild does not write these; a stale one is removed instead.
    derived: bool = False
    # Set on a derived spec with dead paths once removal was attempted:
    # "removed"; "rewritten" (a side turn rewrote it healthy meanwhile);
    # "kept" (its dead paths are its base's own and that base's row in this
    # report carries them); "unresolved" (its dead paths are its base's own but
    # that base is outside this scan, a project agent, so nothing else reports
    # them); or "refused" (not provably ours, or changed under us). None when
    # removal was not attempted.
    outcome: str | None = None


@dataclass
class DeadPathReport:
    """Aggregate result across every spec in the agents dir."""

    results: list[SpecResult] = field(default_factory=list)

    @property
    def foreign_dead(self) -> list[SpecResult]:
        return [r for r in self.results if not (r.managed or r.derived) and r.dead]

    @property
    def managed_dead(self) -> list[SpecResult]:
        return [r for r in self.results if r.managed and r.dead]

    @property
    def derived_dead(self) -> list[SpecResult]:
        return [r for r in self.results if r.derived and r.dead]

    @property
    def unreadable(self) -> list[SpecResult]:
        return [r for r in self.results if r.unreadable]

    @property
    def repair_failed(self) -> list[SpecResult]:
        return [
            r
            for r in self.results
            if (r.managed and r.repaired is False)
            or (r.derived and r.outcome in ("refused", "unresolved"))
        ]

    @property
    def has_findings(self) -> bool:
        """Whether anything worth surfacing was found.

        A managed spec that was repaired AND re-verified clean is NOT a finding
        — the repair is the whole point, and reporting a self-healed spec as a
        problem would make doctor exit nonzero on a state it just fixed.
        """
        return bool(self.foreign_dead or self.unreadable or self.repair_failed)


def _sanitize_for_terminal(value: str) -> str:
    """Render terminal controls visibly using the shared detection policy.

    Doctor keeps escape locations diagnosable instead of deleting them, so its
    replacement semantics intentionally differ from :func:`safe_terminal_line`.
    The control-sequence set itself is still single-sourced.
    """

    def _visible(match: object) -> str:
        text = match.group(0)  # type: ignore[attr-defined]
        return "".join(
            (
                ch
                if ch == "\t" or (0x20 <= ord(ch) <= 0x7E) or ord(ch) >= 0xA0
                else "\\x" + format(ord(ch), "02x")
            )
            for ch in text
        )

    rendered = _TERMINAL_CTRL_RE.sub(_visible, value)
    # The shared CLI sanitizer deliberately preserves line structure, but doctor
    # embeds untrusted fields inside its own lines, so a raw LF would let a field
    # forge extra rows. Render it as the visible literal instead.
    return rendered.replace("\n", "\\x0a")


def _colon_scan_rejects(value: str) -> bool:
    """Whether *value* looks like a POSIX ``PATH``-style colon-joined list.

    A colon flanked by a path separator (``/``), or a trailing colon, is the
    list-separator shape (``/usr/bin:/bin``). A lone drive-letter colon
    (``C:\\Users\\...``) has no adjacent ``/`` and is NOT rejected here, so a
    real Windows path is left alone. Split out from
    :func:`_looks_like_single_absolute_path` so the list-detection can be tested
    without depending on the platform-specific ``os.path.isabs``.
    """
    if "/" not in value:
        return False
    for i, ch in enumerate(value):
        if ch != ":":
            continue
        if i == 1 and value[0].isalpha() and i + 1 < len(value) and value[i + 1] in ("/", "\\"):
            # Drive-letter colon (``C:/x`` or ``C:\x``) — a Windows path, not
            # a list separator, even though a ``/`` follows it.
            continue
        before = value[i - 1] if i > 0 else ""
        after = value[i + 1] if i + 1 < len(value) else ""
        if before == "/" or after == "/" or after == "":
            return True
    return False


def _is_rooted_on_this_host(value: str) -> bool:
    """Whether *value* names one place on this host whatever the current drive.

    The gate for args and env values. Absolute, and on Windows with a drive
    letter or a UNC share. A rooted value with no drive (``/c``, ``\\x``) there
    is a ``cmd /c`` switch far more often than a path, and Python up to 3.12
    calls it absolute while 3.13 does not; requiring the drive gives one answer
    on every version. ``C:x`` is relative to that drive's current folder and is
    not absolute in either version. A ``command`` is no switch and has its own
    test, :func:`_command_is_rooted`.
    """
    if not os.path.isabs(value):
        return False
    return not platform_compat.IS_WINDOWS or bool(ntpath.splitdrive(value)[0])


def _command_is_rooted(command: str) -> bool:
    """Whether a ``command`` names a file by its root rather than a program on ``PATH``.

    On Windows a command with a root is a path to check: a leading separator
    with or without a drive (``\\tools\\x.exe`` on the current drive,
    ``C:\\x.exe``) or a UNC share. Read from ``ntpath.splitdrive`` and the first
    character after the drive, so the answer is the same on every Python
    version. ``C:x`` is relative to that drive's current folder and is not
    checked. On POSIX it is ``os.path.isabs``.
    """
    if not platform_compat.IS_WINDOWS:
        return os.path.isabs(command)
    drive, tail = ntpath.splitdrive(command)
    return drive.startswith(("\\\\", "//")) or tail[:1] in ("\\", "/")


def _looks_like_single_absolute_path(value: str) -> bool:
    """Whether *value* looks like exactly ONE absolute path.

    Colon-joined values like ``PATH`` (``/usr/bin:/bin``) are NOT single paths
    and must not be stat-ed as one — that is the explicit false-positive to
    avoid. The Windows list separator ``;`` is rejected for the same reason, as
    is the comma separator that multi-value CLI flags conventionally use
    (``--search-dirs /opt/a,/opt/b``). A Windows drive path
    (``C:\\Users\\...``) legitimately contains a colon, so the colon test is
    scoped to the POSIX list-separator shape (see
    :func:`_colon_scan_rejects`), leaving a bare drive-letter colon alone.

    Only absolute paths are considered (:func:`_is_rooted_on_this_host`): a bare
    token, a URL, a flag, a drive-less Windows switch, or a relative value is not
    something whose absence on THIS host is meaningful.
    """
    if not value or not _is_rooted_on_this_host(value):
        return False
    # Windows PATH-style list — never a single path.
    if ";" in value:
        return False
    # Comma-joined list — the separator multi-value CLI flags conventionally
    # take. A comma is legal in a POSIX filename, so this trades a rare false
    # negative (a real path containing a comma stops being checked) for
    # removing a guaranteed false positive on every list-valued arg — the same
    # blanket trade already made for ``;`` above. (``:`` is screened in scoped
    # form instead, so a Windows drive path survives it.)
    if "," in value:
        return False
    # POSIX PATH-style list.
    if _colon_scan_rejects(value):
        return False
    # A newline-joined blob is not one path either.
    if "\n" in value:
        return False
    return True


def _path_is_dead(value: str) -> bool:
    """Whether an absolute path no longer exists on disk (a stat check).

    ``os.path.exists`` follows symlinks, so a live symlink to a live target
    reads present and a dangling one reads dead — both correct for "would this
    command/arg/env still resolve".
    """
    try:
        return not os.path.exists(value)
    except OSError:
        # A path so malformed the OS refuses to stat it is, for our purpose,
        # unusable — report it as dead rather than crashing the walk.
        return True


def _not_yet_written(value: str) -> bool:
    """Whether a missing env path is a file under the live data home not written yet.

    A server can be told, through its env, where a file it creates on first use
    will live (a sign-in credentials file at ``<data home>/<server>/<name>.json``).
    Until then the path is missing, and the rebuild writes the same value back,
    so flagging it would keep doctor red on a healthy install. Excused only when
    all of these hold, so a removed venv, a reaped checkout or a dead data home
    is still reported:

    * the value resolves inside the data home this process resolves, which exists;
    * its last part has a file suffix (``credentials.json``), so a gone folder
      (``venvs/x``, ``apps/x``, ``scratch/<session>/repo/src``) is not excused;
    * its folder exists, or that folder's own parent does (the server's folder
      under the data home can be missing before its first sign-in too).

    shortcut: a file with a suffix that was deleted from a live folder in the
    data home is not reported; read the server's own manifest for the files it
    writes if that ever matters.
    """
    try:
        home = peek_data_home()
        if not home.is_dir():
            return False
        real_home = os.path.normcase(os.path.realpath(home))
        real_value = os.path.normcase(os.path.realpath(value))
        if os.path.commonpath([real_home, real_value]) != real_home:
            return False
        parent = os.path.dirname(real_value)
        return bool(os.path.splitext(os.path.basename(real_value))[1]) and (
            os.path.isdir(parent) or os.path.isdir(os.path.dirname(parent))
        )
    except (OSError, ValueError, RuntimeError):
        # ValueError: commonpath across drives on Windows, or a NUL byte.
        # RuntimeError: no home directory to resolve the data home from.
        return False


#: Env KEY substrings that mark an entry's VALUE as potentially secret.
#: Display-redaction only, biased toward redacting: the locator (``env[KEY]``)
#: still names the entry, so a redacted report stays fully actionable, while a
#: missed redaction prints a live secret into terminal output that routinely
#: gets pasted into bug reports. A slash-prefixed token value can pass the
#: single-absolute-path shape test, so the VALUE shape alone cannot be trusted.
_CREDENTIAL_KEY_MARKERS: tuple[str, ...] = (
    "TOKEN",
    "SECRET",
    "PASSWORD",
    "PASSWD",
    "CREDENTIAL",
    "APIKEY",
    "API_KEY",
    "AUTH",
    "PRIVATE",
)

#: Flags whose OPERAND is an opaque identifier, never a filesystem path.
#: Some namespace and scope identifiers are conventionally slash-prefixed
#: (``--scope /spaces/ns_abc123``), which makes them absolute-path-SHAPED while
#: being unresolvable on any host by design. That is indistinguishable from a
#: genuinely removed directory by value alone: such an operand is absolute, is a
#: single value, and does not exist. The only signal that separates them is
#: POSITIONAL — which flag the value is the operand of — so the skip has to read
#: the preceding argument rather than the value.
#:
#: Deliberately a short, literal set rather than a heuristic. A heuristic here
#: would trade a guaranteed false positive for an unbounded false NEGATIVE, and a
#: dead-path check that silently stops reporting real dead paths is worse than one
#: that over-reports.
_IDENTIFIER_FLAGS: frozenset[str] = frozenset({"--scope", "--namespace", "--space"})

_REDACTED_VALUE = "<redacted: credential-shaped key>"


def _credential_shaped_key(key: str) -> bool:
    upper = key.upper()
    return any(marker in upper for marker in _CREDENTIAL_KEY_MARKERS)


def _is_identifier_operand(args: list, i: int) -> bool:
    """Whether ``args[i]`` is the operand of an identifier-taking flag.

    Read BEFORE the value is tested, so the operand is never stat-ed. Deciding it
    afterwards reaches the same report but performs the filesystem probe the
    module docstring promises not to perform.
    """
    if i == 0:
        return False
    prev = args[i - 1]
    return isinstance(prev, str) and prev in _IDENTIFIER_FLAGS


def _launcher(command: object) -> str:
    """*command*'s program name as the launcher rules read it: ``...\\Docker.EXE`` is ``docker``."""
    if not isinstance(command, str):
        return ""
    return ntpath.basename(command).casefold().removesuffix(".exe")


def _runs_in_wsl(command: object) -> bool:
    """Whether *command* is the WSL launcher (``wsl``, ``wsl.EXE``, ``...\\wsl.exe``).

    ``wsl.exe -d <distro> -- /home/me/bin/server`` hands everything after its own
    options to the Linux distro: each arg is a ``wsl`` option or the distro's
    command line, and its paths resolve inside the distro, never on this host, so
    none of the args is stat-ed. Looking inside the distro would mean starting
    ``wsl.exe``, which is slow and can boot the WSL VM, so the check does not.
    The launcher's own ``command`` path and its ``env`` values are Windows-side
    and are still checked. ``ntpath.basename`` splits on both separators, so the
    test reads the same on every platform.
    """
    return _launcher(command) == "wsl"


#: Container launchers whose ``run`` hands the args after the image to the container.
_CONTAINER_LAUNCHERS: frozenset[str] = frozenset({"docker", "podman"})

#: ``run`` options MCP launch lines use, by whether the next arg is their value.
_CONTAINER_RUN_SWITCHES: frozenset[str] = frozenset(
    "-i -t -d --interactive --tty --detach --rm --init --privileged --read-only".split()
)
_CONTAINER_RUN_VALUE_OPTIONS: frozenset[str] = frozenset(
    "-e --env --env-file -v --volume --mount -w --workdir -u --user -p --publish"
    " --name --network --entrypoint --platform".split()
)
#: Of those, the ones whose value is a path inside the container, as a lone ``-v /data`` is.
_CONTAINER_PATH_OPTIONS: frozenset[str] = frozenset({"-w", "--workdir", "--entrypoint"})


def _run_option_width(arg: str) -> int:
    """How many args the ``run`` option *arg* spans; 0 when the tables do not name it."""
    if arg in _CONTAINER_RUN_VALUE_OPTIONS:
        return 2
    if arg.startswith("--"):
        return 1 if arg in _CONTAINER_RUN_SWITCHES or "=" in arg else 0
    # A short switch alone (-i) or in a cluster (-it).
    return 1 if len(arg) > 1 and all(f"-{c}" in _CONTAINER_RUN_SWITCHES for c in arg[1:]) else 0


def _container_side_args(command: object, args: list) -> set[int]:
    """Indices of the args *command* hands a container, whose paths are never this host's.

    ``docker run [OPTIONS] IMAGE [COMMAND] [ARG...]`` (``podman run`` and
    ``container run`` alike) hands the container the args after the image
    (``mcp/filesystem /projects``) and the values of the options that name a
    path inside it (``-w /app``, ``--entrypoint``, a lone ``-v /data``); the
    other options' values (``--env-file``) are this host's and are still checked.
    The image is placed only when every option before it is in the literal
    tables above or is one ``--name=value`` arg: any other option, a non-string
    arg, an empty image, ``sudo docker``, ``exec`` and other runtimes leave every
    arg checked, so a misread option never passes a host path off as the container's.
    """
    if _launcher(command) not in _CONTAINER_LAUNCHERS or not all(isinstance(a, str) for a in args):
        return set()
    if args[:1] == ["run"]:
        i = 1
    elif args[:2] == ["container", "run"]:
        i = 2
    else:
        i = len(args)
    container_side: set[int] = set()
    while i < len(args):
        arg = args[i]
        if not arg.startswith("-"):
            return container_side.union(range(i + 1, len(args))) if arg else set()
        width = _run_option_width(arg)
        if not width or i + width > len(args):
            return set()
        lone_volume = arg in ("-v", "--volume") and ":" not in args[i + 1]
        if arg in _CONTAINER_PATH_OPTIONS or lone_volume:
            container_side.add(i + 1)
        i += width
    return set()


def _is_dead_candidate(where: str, path: str) -> bool:
    """Whether one probed value is dead; an env file not yet written under the data home is not.

    Only env values get the data-home excuse: a ``command`` or an arg under the
    data home (an app's server script) that is gone is a real dead path.
    """
    if not _path_is_dead(path):
        return False
    return not (where.startswith("env[") and _not_yet_written(path))


def _server_path_candidates(entry: dict) -> list[tuple[str, str, str]]:
    """``(where, path, shown)`` for every value of one ``mcpServers`` entry the walk would probe.

    The shape screens live here, so every consumer of the walk agrees on what
    counts as a path: a rooted ``command``, an absolute single-path arg that
    is not an identifier operand (never under the WSL launcher, nor one a
    container ``run`` hands its container), an absolute
    single-path env value. ``shown`` is the value as a report may print it: an
    env value under a credential-shaped key is redacted at RECORD CREATION, not
    at print time, so every consumer (section prints, the issues summary doctor
    joins into its final line) is safe by construction.
    """
    rows: list[tuple[str, str, str]] = []

    command = entry.get("command")
    if isinstance(command, str) and _command_is_rooted(command):
        rows.append(("command", command, command))

    args = entry.get("args")
    if isinstance(args, list) and not _runs_in_wsl(command):
        container_side = _container_side_args(command, args)
        for i, arg in enumerate(args):
            if (
                isinstance(arg, str)
                and i not in container_side
                and not _is_identifier_operand(args, i)
                and _looks_like_single_absolute_path(arg)
            ):
                rows.append((f"args[{i}]", arg, arg))

    env = entry.get("env")
    if isinstance(env, dict):
        for key, val in env.items():
            if isinstance(val, str) and _looks_like_single_absolute_path(val):
                shown = _REDACTED_VALUE if _credential_shaped_key(str(key)) else val
                rows.append((f"env[{key}]", val, shown))

    return rows


def _walk_server_paths(server: str, entry: dict) -> list[DeadPath]:
    """Collect dead absolute paths from one ``mcpServers`` entry."""
    return [
        DeadPath(spec="", server=server, where=where, path=shown)
        for where, path, shown in _server_path_candidates(entry)
        if _is_dead_candidate(where, path)
    ]


def server_path_rows(data: dict) -> set[tuple[str, str, str]]:
    """Every ``(server, where, path)`` the walk would probe in parsed spec *data*, unprobed and RAW.

    The text the walk reads, with none of the stat calls and none of the
    display redaction: a caller comparing a derived spec's paths with its
    base's (the derived-spec removal doctor delegates to) learns which of them
    the base names without touching any path the base holds, and compares the
    values themselves, since two redacted rows under one credential-shaped key
    would match whatever paths they hide. Never for display.
    """
    servers = data.get("mcpServers")
    if not isinstance(servers, dict):
        return set()
    return {
        (str(server), where, path)
        for server, entry in servers.items()
        if isinstance(entry, dict)
        for where, path, _shown in _server_path_candidates(entry)
    }


def spec_dead_paths(data: dict, spec: str) -> list[DeadPath]:
    """The dead absolute paths in parsed spec *data*'s ``mcpServers``, tagged with *spec*.

    The walk :func:`_walk_spec` performs after reading a file, exposed on the
    parsed object so a caller that already holds one (the derived-spec removal
    doctor delegates to) judges it the same way doctor does.
    """
    servers = data.get("mcpServers")
    if not isinstance(servers, dict):
        return []
    dead: list[DeadPath] = []
    for server, entry in servers.items():
        if not isinstance(entry, dict):
            continue
        for dp in _walk_server_paths(str(server), entry):
            dp.spec = spec
            dead.append(dp)
    return dead


@dataclass
class _Walked:
    """What :func:`_walk_spec` found in one spec file."""

    dead: list[DeadPath] = field(default_factory=list)
    unreadable: str | None = None
    derived: bool = False


def _walk_spec(spec_path: Path) -> _Walked | None:
    """Read one spec file and collect its dead paths (fail-open per file).

    An unreadable / non-object / malformed spec yields an ``unreadable`` reason
    and no dead paths rather than raising, so one bad file never aborts the
    whole check. Returns ``None`` for a markdown file with no opening
    frontmatter fence (a README, a prompt fragment): it is not a spec, and
    every other agents-folder reader skips it through
    :func:`~kiro_crew.agent_discovery.plain_markdown_document`. A fenced file
    that fails to parse is still reported as malformed. ``derived`` is set when
    the parsed spec carries the side chat's owner marker.
    """
    # Deferred: agent_discovery reaches config.loader through hooks, and this
    # module is imported by the doctor before that load has run.
    from kiro_crew.agent_discovery import plain_markdown_document, read_agent_spec_strict
    from kiro_crew.dashboard.side_readonly_spec import is_owned_readonly_spec

    form = "frontmatter" if is_markdown_spec(spec_path) else "JSON"
    try:
        # The hardened reader, so a symlink in the user-writable agents dir is
        # resolved and vetted before the doctor reads what it points at.
        data = read_agent_spec_strict(spec_path, operation="doctor", source="cli")
    except OSError as exc:
        return _Walked(unreadable=f"unreadable ({exc.strerror or exc})")
    except UnicodeError as exc:
        # A non-UTF-8 / binary file dropped into the agents dir decodes with a
        # UnicodeDecodeError (a UnicodeError, NOT an OSError, and named before
        # ValueError because it is one) — reported as unreadable rather than
        # aborting the whole walk, keeping the check fail-open per file.
        return _Walked(unreadable=f"not valid UTF-8 ({exc})")
    except ValueError as exc:
        if is_markdown_spec(spec_path) and plain_markdown_document(spec_path):
            return None
        return _Walked(unreadable=f"malformed {form} ({exc})")
    if not isinstance(data, dict):
        return _Walked(unreadable=f"top-level {form} is not an object")
    return _Walked(dead=spec_dead_paths(data, spec_path.name), derived=is_owned_readonly_spec(data))


def _default_repair() -> None:
    """Repair managed specs by rewriting them from the current install.

    Delegates to the existing authoritative rebuild path
    (:func:`kiro_crew.agent.rebuild_agent_config`), which re-resolves every
    managed server's command/args/env against this install and drops any server
    whose command no longer resolves. Imported lazily to keep this module's
    import graph light and to avoid an import cycle (``agent`` imports the config
    plane this module also reaches).
    """
    from kiro_crew.agent import rebuild_agent_config

    rebuild_agent_config()


def _report_only() -> None:
    """No-op repair: the pass records findings without rewriting anything."""


def _remove_stale_derived(spec_path: Path) -> str:
    """Remove the side chat's derived spec at *spec_path*; its ``RemovalOutcome``.

    Delegates to the module that writes these files, which re-reads the file
    under its publication lock, judges it stale again (dead paths its current
    base does not carry) and unlinks only the inode it judged. Deferred import
    for the same reason as :func:`_default_repair`.
    """
    from kiro_crew.dashboard.side_readonly_spec import remove_stale_readonly_spec

    try:
        return remove_stale_readonly_spec(spec_path)
    except Exception:
        logger.warning("stale derived spec %s could not be removed", spec_path.name, exc_info=True)
        return "refused"


def _as_rebuilt(entry: dict) -> dict:
    """*entry* with ``args`` and ``env`` expanded the way the rebuild writes them."""
    from kiro_crew.env import expand_spec_args

    view = dict(entry)
    if isinstance(view.get("args"), list):
        view["args"] = expand_spec_args(view["args"])
    env = view.get("env")
    if isinstance(env, dict):
        view["env"] = dict(zip(env, expand_spec_args(list(env.values()))))
    return view


def _file_sets(servers: dict, dp: DeadPath) -> bool:
    """Whether a user MCP file's *servers* hold *dp*'s dead value at the same place.

    The server is matched by name, or by the slash-free alias the spec stores it
    under.
    """
    for name, entry in servers.items():
        if isinstance(entry, dict) and mcp_server_alias(str(name)) == dp.server:
            hits = _walk_server_paths(dp.server, _as_rebuilt(entry))
            if any((hit.where, hit.path) == (dp.where, dp.path) for hit in hits):
                return True
    return False


def _attribute_to_user_files(dead: list[DeadPath]) -> None:
    """Set ``source`` on each dead path the user's own MCP file sets.

    A rebuild copies a server's ``args`` and ``env`` from the user's MCP file as
    written, so a dead path there comes back on every rebuild and only an edit to
    that file clears it. The source is the first file, in the rebuild's order,
    that holds the same dead value at the same place.
    """
    # Deferred like _default_repair, for the same import graph and cycle.
    from kiro_crew.agent import user_mcp_files

    files = [(path, user_json.load_mcp_servers(path)) for path in user_mcp_files()]
    for dp in dead:
        dp.source = next((path for path, servers in files if _file_sets(servers, dp)), None)


def check_dead_paths(
    *, agents_dir: Path | None = None, repair=_default_repair, remove_derived: bool = True
) -> DeadPathReport:
    """Walk every agent spec and report (and repair managed) dead paths.

    Args:
        agents_dir: The agents directory to scan. Defaults to
            :func:`kiro_agents_dir_path`. Callers that resolve the agents dir
            themselves (notably ``kirocrew doctor``, which has its OWN override
            hook) MUST pass their resolved directory so the scan and any repair
            operate on the SAME directory the caller is inspecting — otherwise
            the scan could stat the live ``~/.kiro/agents`` while the caller is
            pointed elsewhere, and a dead managed path would trigger a rebuild
            against specs the caller never meant to touch.
        repair: Zero-arg callable invoked once, only when a managed spec has a
            dead path, to rewrite the managed specs from the current install.
            Defaults to :func:`_default_repair`. Injectable so tests can drive
            the repair + re-verify contract without a full rebuild, and so a
            caller can pass a no-op to get a report-only pass over the managed
            specs.
        remove_derived: Whether a side-chat derived spec with dead paths is
            removed from *agents_dir*. ``False`` reports it and leaves it; the
            settings assistant's probe passes that, and a scan redirected away
            from the ambient agents dir with the default repair is degraded to
            it along with the rebuild.

    Returns:
        A :class:`DeadPathReport`. Managed specs that had dead paths are
        re-walked after the repair; ``SpecResult.repaired`` records whether the
        rebuild cleared them. A derived spec with dead paths is judged AFTER
        that repair, so a path the rebuild just cleared from the base counts as
        stale in the derived copy: the file is removed (the next side turn
        writes it again) and ``SpecResult.outcome`` records what happened. The
        removal re-reads the file under the publisher's lock and judges it
        again, so a file without the owner marker, one a side turn rewrote
        meanwhile, or one whose dead paths its base still carries is never
        removed.
    """
    report = DeadPathReport()
    ambient = kiro_agents_dir_path()
    if agents_dir is None:
        agents_dir = ambient
    elif repair is _default_repair and agents_dir.resolve() != ambient.resolve():
        # The caller redirected the SCAN but kept the default repair, and the
        # default repair (rebuild_agent_config) writes wherever the AMBIENT
        # environment resolves -- not the scanned directory. Running it here
        # would judge specs in one directory and rewrite specs in another
        # (e.g. a test scanning a fixture dir triggering a rebuild of the
        # operator's real specs). Degrade to report-only; a caller that wants
        # repair on a redirected directory must inject a repair bound to it.
        repair = _report_only
        remove_derived = False
    if not agents_dir.is_dir():
        return report

    managed_names = set(OWNED_KIRO_AGENT_FILES)
    managed_needs_repair = False

    for spec_path in iter_agent_spec_files(agents_dir):
        managed = spec_path.name in managed_names
        walked = _walk_spec(spec_path)
        if walked is None:
            continue
        result = SpecResult(
            spec=spec_path.name,
            managed=managed,
            dead=walked.dead,
            unreadable=walked.unreadable,
            derived=walked.derived and not managed,
        )
        report.results.append(result)
        if managed and walked.dead:
            managed_needs_repair = True

    if managed_needs_repair:
        _repair_managed(report, agents_dir, repair)
    if remove_derived:
        # After the rebuild: a derived copy of a path the rebuild just cleared
        # is stale, while one its base still carries is the base's finding.
        for result in report.derived_dead:
            result.outcome = _remove_stale_derived(agents_dir / result.spec)
            if result.outcome == "kept":
                result.outcome = _kept_outcome(report, result, agents_dir / result.spec)
    survived = [dp for r in report.repair_failed if r.managed for dp in r.dead]
    if survived:
        _attribute_to_user_files(survived)
    return report


def _kept_outcome(report: DeadPathReport, result: SpecResult, spec_path: Path) -> str:
    """Why a derived spec the removal kept is not a finding of its own, or that it is.

    The removal re-read the file and found nothing stale: either a side turn
    rewrote it healthy meanwhile (``rewritten``), or every dead path it holds
    is its base's own. The base's row owns that finding only when the base is
    in this scan (``kept``); a project agent's base is read from its checkout,
    so its dead paths reach no other row and the copy's rows are reported
    (``unresolved``), with the base named for the fix.
    """
    after = _walk_spec(spec_path)
    if after is None or not after.dead:
        return "rewritten"
    result.dead = after.dead
    rows = {(dp.server, dp.where, dp.path) for dp in after.dead}
    for other in report.results:
        # A repaired row keeps the list it was judged on, and names nothing
        # that is still broken.
        if other is result or other.derived or other.repaired:
            continue
        if rows <= {(dp.server, dp.where, dp.path) for dp in other.dead}:
            return "kept"
    return "unresolved"


def _repair_managed(report: DeadPathReport, agents_dir: Path, repair) -> None:
    """Run *repair* once for the whole managed set, then re-verify each managed spec that was dead."""
    try:
        repair()
    except Exception:
        logger.warning("dead-path repair via rebuild failed", exc_info=True)
        # Leave repaired=None on the affected specs — the re-verify below still
        # runs and will record whether anything changed on disk regardless.

    for result in report.results:
        if not (result.managed and result.dead):
            continue
        # A managed spec is never a plain markdown document; treat one that
        # became so after the repair as unreadable rather than as repaired.
        after = _walk_spec(agents_dir / result.spec) or _Walked(unreadable="not an agent spec")
        result.repaired = not after.dead and after.unreadable is None
        if not result.repaired:
            # Surface what survived so a stuck repair is still diagnosable.
            result.dead = after.dead
            result.unreadable = after.unreadable


def _dead_path_row(dp: DeadPath) -> str:
    """``server.where: path``, sanitized for the terminal."""
    loc = f"{dp.server}.{dp.where}" if dp.server else dp.where
    return f"{_sanitize_for_terminal(loc)}: {_sanitize_for_terminal(dp.path)}"


def _home_relative(path: Path) -> str:
    """*path* as ``~/...`` when it sits under the home directory, else as is."""
    try:
        return "~/" + path.relative_to(Path.home()).as_posix()
    except (RuntimeError, ValueError):
        return str(path)


def doctor_dead_paths(issues: list[str], *, agents_dir: Path | None = None) -> None:
    """Render the ``Agent Spec Paths`` section of ``kirocrew doctor``.

    Managed specs with dead paths are repaired in place; a repaired-and-clean
    spec is reported as auto-fixed and is NOT counted as an issue. A dead path
    the user's own MCP file sets is listed once under that file, with the edit
    and rebuild that clear it. A side-chat derived spec with dead paths its base
    does not carry is removed and reported as auto-fixed (the next side turn
    writes it again); one whose dead paths are its base's own is kept, and its
    base's row is the finding when that base is in this scan, else the copy's
    rows are. Foreign specs are report-only (naming the spec, server, and dead
    path).
    Malformed / unreadable specs are reported. Anything that is a real,
    unresolved finding — a foreign dead path, an unreadable spec, a dead path a
    user file sets, a repair that did not take, or a stale derived spec that
    could not be removed — is appended to *issues* so ``kirocrew doctor`` exits
    nonzero and the failure class is diagnosable in one step.

    Args:
        issues: doctor's exit-code channel; real findings are appended here.
        agents_dir: The agents directory doctor is inspecting. Passed straight
            through to :func:`check_dead_paths` so the scan (and any repair) run
            against the SAME directory the rest of doctor uses, honoring doctor's
            own agent-dir override rather than re-resolving the live home. When
            ``None`` the check resolves the live agents dir itself.

    Best-effort: a failure inside the walk must not abort the whole doctor run,
    whose job is to diagnose exactly this kind of breakage.
    """
    print("\nAgent Spec Paths")
    try:
        report = check_dead_paths(agents_dir=agents_dir)
    except Exception as exc:  # noqa: BLE001 — doctor must survive a broken walk
        print(f"  paths:       ⚠️  could not check ({exc})")
        return

    if not report.results:
        print("  paths:       ⏹ no agent specs found")
        return

    # Every managed spec carries the user files' servers, so a row a user file
    # sets is listed once under that file rather than once per spec.
    by_user_file: dict[Path, dict[str, None]] = {}
    for result in report.managed_dead:
        spec = _sanitize_for_terminal(result.spec)
        if result.repaired:
            print(f"  {spec}: ✅ dead paths repaired from the current install")
            continue
        for dp in result.dead:
            if dp.source is not None:
                by_user_file.setdefault(dp.source, {})[_dead_path_row(dp)] = None
        stuck = [dp for dp in result.dead if dp.source is None]
        if not (stuck or result.unreadable):
            continue
        print(f"  {spec}: ❌ managed spec has dead paths the rebuild did not clear")
        for dp in stuck:
            print(f"      {_dead_path_row(dp)}")
        if result.unreadable:
            print(f"      (re-read failed: {_sanitize_for_terminal(result.unreadable)})")
        issues.append(f"agent spec dead paths: {spec}")

    for path, rows in by_user_file.items():
        shown = _sanitize_for_terminal(_home_relative(path))
        what = "a path that no longer exists" if len(rows) == 1 else "paths that no longer exist"
        print(f"  {shown}: ❌ sets {what}")
        for row in rows:
            print(f"      {row}")
        issues.append(f"missing MCP server path in {shown}")
    if by_user_file:
        print("  Fix: correct each path in its file, then run `kirocrew setup --agent-only`.")
        print("       If you no longer use a server, delete it from its file, then run")
        print("       `kirocrew setup --agent-only --clean`.")

    for result in report.derived_dead:
        spec = _sanitize_for_terminal(result.spec)
        if result.outcome == "removed":
            print(f"  {spec}: ✅ stale derived spec removed; a side chat turn derives it again")
            continue
        if result.outcome == "rewritten":
            print(f"  {spec}: ✅ derived spec rewritten by a side chat turn meanwhile")
            continue
        if result.outcome == "kept":
            # The base's own row carries the finding.
            print(f"  {spec}: ⏹ derived spec kept: its dead paths are its base's, fixed with it")
            continue
        if result.outcome == "unresolved":
            why = "its dead paths are its base's, a project agent outside this scan"
        elif result.outcome == "refused":
            why = "could not be removed"
        else:
            why = "not removed: report-only"
        print(f"  {spec}: ❌ derived spec has dead paths ({why})")
        for dp in result.dead:
            print(f"      {_dead_path_row(dp)}")
        issues.append(f"stale derived agent spec: {spec}")

    for result in report.foreign_dead:
        spec = _sanitize_for_terminal(result.spec)
        print(f"  {spec}: ⚠️  foreign spec has dead paths (not repaired — not ours)")
        for dp in result.dead:
            print(f"      {_dead_path_row(dp)}")
        issues.append(f"foreign agent spec dead paths: {spec}")

    for result in report.unreadable:
        # A managed spec whose re-read failed is already reported above.
        if result.managed and result.dead:
            continue
        print(
            f"  {_sanitize_for_terminal(result.spec)}: ⚠️  {_sanitize_for_terminal(result.unreadable or '')}"
        )
        issues.append(f"unreadable agent spec: {_sanitize_for_terminal(result.spec)}")

    if not report.has_findings and not report.managed_dead and not report.derived_dead:
        print("  paths:       ✅ all agent spec paths resolve")
