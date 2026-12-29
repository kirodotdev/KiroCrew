"""Mint a remote KiroCrew dashboard token over SSH.

Build the shell snippet that runs ``kirocrew token`` on the remote desktop and
parse the JWT out of the URL it prints. Lifting this into the gateway lets the
``SshTunnelManager`` (Stage 4) mint a per-instance token at connect time without
reinventing the bin-candidate search.

Security (standard practices):

* The minted token is a short-lived (≤20h) bearer credential. It is **never
  logged** and is returned only to the in-memory caller.
* ``ssh`` is invoked via ``create_subprocess_exec`` with an argv list (no shell
  on the *local* side), so ``ssh_host`` cannot inject local shell syntax.
* The *remote* command is necessarily a single string the remote shell runs.
  Its only variable parts are the candidate bin paths (hard-coded literals), a
  user ``remote_bin`` (charset-validated by the registry / tunnel manager before
  reaching here), and ``ttl`` (validated by :func:`_validate_ttl`).
"""

from __future__ import annotations

import asyncio
import logging
import os
import re
import shutil
import subprocess
from typing import Any, NamedTuple

from kiro_crew import platform_compat
from kiro_crew.cloud import ssm as cloud_ssm
from kiro_crew.config.paths import CONFIG_DIR_NAME, LEGACY_CONFIG_DIR_NAME
from kiro_crew.deploy.engine import refresh_aws_tool_trust, refused_aws_tool, tool_spawn_env
from kiro_crew.instances.constants import (
    DEFAULT_MINT_TIMEOUT_SECS,
    DEFAULT_SSM_MINT_TIMEOUT_SECS,
    MINT_TIMEOUT_CEILING_SECS,
    TTL_PATTERN,
)
from kiro_crew.instances.ssh_tunnel_manager_child_text import _strip_benign_ssh_noise
from kiro_crew.platform_compat import kill_and_reap
from kiro_crew.program_resolution import path_via, resolution_record
from kiro_crew.security import StreamRedactor, redact
from kiro_crew.ssh_auth_refusal import is_ssh_auth_refusal

logger = logging.getLogger(__name__)

# Sentinel meaning "no custom bin path — try every candidate". Stored as-is;
# never executed locally.
DEFAULT_REMOTE_BIN = "$HOME/.local/bin/kirocrew"

# Non-interactive SSH shells don't source ~/.zshrc, so PATH may be minimal. Each
# candidate is a full path the remote shell can exec directly. The third entry
# is the managed-launcher directory :data:`kiro_crew.env._EXTRA_PATH_DIRS`
# already searches locally: a remote provisioned by such an installer has its
# ``kirocrew`` there and in neither of the first two; without this entry every
# mint on such a remote exits 127 and only ``remote_bin`` gets it past that.
REMOTE_BIN_CANDIDATES: tuple[str, ...] = (
    "$HOME/.local/bin/kirocrew",  # install.sh / source install
    "$HOME/.kirocrew-app/.venv/bin/kirocrew",  # one-liner installer venv
    "$HOME/.toolbox/bin/kirocrew",  # managed launcher dir (see env._EXTRA_PATH_DIRS)
)

# Printed on the exit-127 path after the per-candidate diagnosis. The ladder
# can never be complete, and the escape hatch exists -- the instance's
# ``remote_bin`` field -- but an error that only lists what was tried leaves
# the operator to find that field on their own. The example is in ``~/`` form
# because that is the spelling the validator accepts (``$`` is refused).
REMOTE_BIN_HINT = (
    "if kirocrew is installed elsewhere on this host, set the instance's "
    "remote_bin setting to its path, e.g. ~/.local/bin/kirocrew"
)

# The first stderr line of the candidate search's no-launcher path. A mint error
# matches on it rather than on exit 127, which a launcher that ran can return too.
NO_LAUNCHER_MARKER = "kirocrew binary not found in any of:"

# ttl accepted by `kirocrew token --ttl`: a positive integer with an h/m suffix
# (e.g. "20h", "30m"). Validated to keep it out of the remote command unchecked.
_TTL_RE = re.compile(TTL_PATTERN)

# Extract the JWT from a `kirocrew token` URL: http://localhost:7777?token=eyJ...
# (also matches https://.../?token=...&foo=bar).
_TOKEN_RE = re.compile(r"[?&]token=([^\s&]+)")

# Bare Kiro Crew token / JWT shape, for scrubbing a token that reached stdout
# outside a URL before a stdout tail is put into an exception message.
#
# The segment count is `{1,4}` REPEATED, not a fixed `head.payload.sig` triple:
# `generate_token` (dashboard/token_auth_tokens.py) mints `payload.signature` — only
# TWO segments — so a three-segment pattern would never match the shape this app
# actually produces, leaving the scrub layer inert against its own tokens. The
# upper bound covers a compact JWE (five segments) so a partial match cannot
# leave a trailing `.ciphertext.tag` behind. Matching is greedy, so all segments
# present are consumed.
_JWT_RE = re.compile(r"eyJ[A-Za-z0-9_-]{4,}(?:\.[A-Za-z0-9_-]+){1,4}")

# How much of a failing remote's stdout to carry in the error (tail, not head —
# the failure reason is the last thing printed).
_OUTPUT_TAIL_CHARS = 300

# How much stdout the scrubbers are allowed to SCAN. The remote's stdout is
# unbounded (whatever the far side printed) and `re` does not release the GIL,
# so scrubbing it whole blocks the gateway's event loop in proportion to its
# size — measured ~1s per MB, i.e. ~13s on a 13MB payload. Bounding the scan
# window keeps the cost flat (~10ms) regardless of what the remote emits. The
# window is 8x the carried tail so a clipped left edge normally falls in noise
# the tail would have dropped anyway. An executor hop is NOT a substitute: with
# the GIL held by `re`, the same 13MB payload still stalled the loop for ~1.1s
# in a thread.
_OUTPUT_SCAN_CHARS = _OUTPUT_TAIL_CHARS * 8

# Stand-in for the run touching the scan window's left edge: the slice may have
# cut it out of the middle of a secret, leaving a suffix the token patterns
# cannot recognise.
#
# The floor is deliberately LOW rather than set to the window-minus-tail
# "reachability" distance. A clipped fragment 2000+ chars from the end looks
# unreachable only if the text keeps its length — but the scrubbers SHRINK it
# (each matched blob collapses to `<redacted>`), so a stdout full of redactable
# material pulls the leading fragment into the carried tail. Measured: with a
# 2100-char floor, a stdout of dense JWT-shaped blobs surfaced a raw clipped
# fragment in the error. Scrubbing the clipped run unconditionally costs nothing
# the tail truncation would have kept anyway.
_CLIPPED_RUN_MIN = 16
_CLIPPED_RUN_RE = re.compile(r"^[A-Za-z0-9_\-.=+/%%:?&]{%d,}" % _CLIPPED_RUN_MIN)
_CLIPPED_MARKER = "<clipped>"

# How much of each pipe of a one-shot ssh run is kept: this many bytes from the
# start and this many from the end. The far side's output is unbounded, and the
# middle is read and dropped, so a remote that prints 100 MB costs this much
# memory, not 100 MB. ``kirocrew token`` prints its URL last, inside the end.
_KEPT_PIPE_BYTES = 256 * 1024
# The line :meth:`_HeadAndTail.joined` puts where the middle was dropped.
_MIDDLE_DROPPED = "<output middle dropped>"
_LINE_ENDS = b"\r\n"
# What ends a word: a cut drops only the word it splits, so a label such as
# ``Bearer`` stays beside its value, as the stdout scan window keeps it.
_WORD_ENDS = b" \t\r\n\x0b\x0c"
_PIPE_CHUNK_BYTES = 64 * 1024

# How long to wait for the remote `kirocrew token` to return before giving up.
# Canonical default lives in instances.constants (user-tunable via
# ``instances.mint_timeout_secs``); aliased here for the local call sites.
_DEFAULT_MINT_TIMEOUT_SECS = DEFAULT_MINT_TIMEOUT_SECS


def _mint_timeout_advice(timeout_secs: float) -> str:
    """Name the setting that budgets a mint, for the end of a timeout message.

    Both transports share it so the next step reads the same over SSH and SSM.
    A budget already at ``MINT_TIMEOUT_CEILING_SECS`` cannot be raised (the
    config loader clamps it), so that case points at the host instead. The one
    setting overrides the mint budget of BOTH transports, so the advice says so:
    a value picked for a slow SSH host could otherwise lower every SSM crew's
    budget below its own default.
    """
    if timeout_secs >= MINT_TIMEOUT_CEILING_SECS:
        return (
            "This budget is already at its maximum, so check that the host is "
            "reachable rather than raising it."
        )
    return (
        "If the host is reachable but slow to answer, raise the budget with "
        "`kirocrew config set instances.mint_timeout_secs <value>` and connect again. "
        "The setting applies to SSH and SSM mints alike, so keep it at or above "
        f"{DEFAULT_SSM_MINT_TIMEOUT_SECS:g}s if any crew connects over SSM."
    )


class TokenMintError(Exception):
    """Raised when minting a remote token fails."""


class HopRetiredError(TokenMintError):
    """The crew holding our hop says that hop is not ours to ride.

    Separate from every other mint failure because the two call for OPPOSITE
    handling. A transport error -- a timeout, a refused connection, a malformed
    reply -- means try again, and the refresh loop's deliberate non-terminal retry
    exists for exactly that. This means the hop is gone: the parent still answers,
    and what it answers is that the crew is not connected there, or not there at
    all. Retrying cannot recover it, and the forward we still hold is pointed at a
    port the parent is now free to give to a different crew, which is how one
    crew's bearer token reaches another crew's gateway.

    So this one is terminal for the forward, and a bare ``False`` could not say so:
    the caller would have to infer "gone" from "failed" and would tear down a
    working chain on a network blip.
    """


class SshAuthRefusedError(TokenMintError):
    """ssh itself was refused the sign-in at the crew's host.

    Exit status 255 (ssh's own failure, not the remote command's) with ssh's own
    refusal in stderr, ``Permission denied (<methods>)``: the key or certificate
    ssh offered was not accepted. A live forwarder keeps the session it opened
    before, so the tunnel can still read connected while every mint meets this.
    Retrying cannot fix it until the person renews the credential, and the remote
    gateway is not the thing to check.
    """

    code = "ssh_auth_refused"


def _validate_ttl(ttl: str) -> str:
    """Return *ttl* if it matches the accepted ``<int>[hm]`` form, else raise."""
    if not _TTL_RE.match(ttl):
        raise TokenMintError(
            f"invalid ttl {ttl!r}: expected a positive integer with 'h' or 'm' "
            "suffix (e.g. '20h', '30m')"
        )
    return ttl


def ttl_to_seconds(ttl: str) -> int:
    """Convert a validated ``<int>[hm]`` ttl string to seconds.

    Schedules proactive token refresh before the cap. Raises
    :class:`TokenMintError` for a malformed ttl.
    """
    ttl = _validate_ttl(ttl)
    value, unit = int(ttl[:-1]), ttl[-1]
    return value * 3600 if unit == "h" else value * 60


def parse_token_from_stdout(stdout: str) -> str:
    """Extract the JWT from a ``kirocrew token`` URL, or ``""`` if absent."""
    match = _TOKEN_RE.search(stdout.strip())
    return match.group(1) if match else ""


def _validate_port(port: int | None) -> int | None:
    """Return *port* if it's a valid TCP port (1-65535), else raise.

    Kept out of the remote command unvalidated — the value is interpolated into
    a shell command line, so it must be a bounded integer.
    """
    if port is None:
        return None
    try:
        p = int(port)
    except (TypeError, ValueError) as e:
        raise TokenMintError(f"invalid port {port!r}: not an integer") from e
    if not (1 <= p <= 65535):
        raise TokenMintError(f"invalid port {p}: out of range 1-65535")
    return p


def _token_subcommand(
    ttl: str | None, port: int | None = None, embed_parent_port: int | None = None
) -> str:
    """Return the ``kirocrew token`` subcommand (ttl/port pre-validated).

    ``--port`` is essential when the remote gateway isn't on the default 7777:
    ``kirocrew token`` calls its own dashboard to mint, so the port must match
    the instance's ``remote_port`` or the mint fails with "connection refused".

    ``--embed-parent-port`` carries the *parent* (embedding) dashboard's port so
    the minted token authorizes exactly that loopback origin as a CSP
    frame-ancestor — how the multi-instance embed renders across ports without a
    hardcoded port or a wildcard.
    """
    cmd = "token"
    if ttl:
        cmd += f" --ttl {ttl}"
    if port:
        cmd += f" --port {port}"
    if embed_parent_port:
        cmd += f" --embed-parent-port {embed_parent_port}"
    return cmd


def build_candidate_command(
    subcommand: str,
    candidates: tuple[str, ...] = REMOTE_BIN_CANDIDATES,
    *,
    marker_port: int | None = None,
) -> str:
    """Remote shell snippet that execs the first available candidate bin.

    Generic over the kirocrew *subcommand* (e.g. ``token``, ``restart``).
    Candidates are hard-coded literals, so double-quote embedding is safe; the
    ``$HOME`` inside each expands at remote-shell parse time. *subcommand* is
    a fixed literal or pre-validated string — never raw user input.

    When *marker_port* is given, the snippet first consults the run-marker the
    *running* gateway wrote for that port (``<data-home>/run/gateway-<port>.bin``,
    probing ``$KIROCREW_HOME`` (else the launcher the default run dir's
    ``gateway-<port>.home`` names) then ``$HOME/.kiro/crew`` then the legacy
    ``$HOME/.kirocrew`` — see :func:`_run_marker_clause`) and execs the launcher
    it names — so mint uses the same venv as the live gateway instead of whatever
    ``~/.local/bin/kirocrew`` happens to point at. Falls through to the candidate
    search when the marker is absent or doesn't name an executable (older
    remotes, or gateway not running), so nothing regresses.
    See :mod:`kiro_crew.instances.run_marker`.
    """
    expanded = " ".join(f'"{p}"' for p in candidates)
    prefix = f"{_run_marker_clause(subcommand, marker_port)} " if marker_port is not None else ""
    return prefix + " ".join(
        [
            f"for b in {expanded}; do",
            '  if [ -x "$b" ]; then',
            f'    exec "$b" {subcommand};',
            "  fi;",
            "done;",
            f'echo "{NO_LAUNCHER_MARKER} {", ".join(candidates)}" >&2;',
            'echo "candidate diagnosis:" >&2;',
            f"for b in {expanded}; do",
            '  if [ -L "$b" ]; then',
            '    __t=$(readlink -f "$b" 2>/dev/null);',
            '    if [ -z "$__t" ] || [ ! -e "$__t" ]; then',
            '      echo "  $b: DANGLING symlink -> $(readlink "$b" 2>/dev/null) (target missing)" >&2;',
            "    else",
            '      echo "  $b: symlink -> $__t (not executable)" >&2;',
            "    fi;",
            '  elif [ ! -e "$b" ]; then',
            '    echo "  $b: absent" >&2;',
            "  else",
            '    echo "  $b: present, NOT executable" >&2;',
            "  fi;",
            '  case "$b" in',
            "    */.venv/bin/*)",
            '      __v="${b%/bin/*}";',
            '      if [ -x "$__v/bin/python" ]; then echo "    $__v/bin/python present" >&2; else echo "    $__v/bin/python MISSING" >&2; fi;',
            "      ;;",
            "  esac;",
            "done;",
            f'echo "{REMOTE_BIN_HINT}" >&2;',
            "exit 127",
        ]
    )


def run_marker_words(port: int) -> tuple[str, tuple[str, ...]]:
    """The run-marker paths for *port* as double-quoted remote shell words.

    ``(pointer, markers)``: the ``gateway-<port>.home`` pointer (a home line, then a
    launcher line) and the ``gateway-<port>.bin`` markers (one launcher line each) in
    the order :func:`_run_marker_clause` probes them. ``${KIROCREW_HOME:+...}`` expands
    to the value only when KIROCREW_HOME is set and non-empty (else an empty word, which
    a reader skips), so an unset override never degrades to a bare ``/run/...`` path.
    The home segments come from the shared config.paths constants, so reader and writer
    never drift apart on a home move.
    """
    fname = f"run/gateway-{int(port)}.bin"
    pointer = f'"$HOME/{CONFIG_DIR_NAME}/run/gateway-{int(port)}.home"'
    markers = (
        f'"${{KIROCREW_HOME:+$KIROCREW_HOME/{fname}}}"',
        f'"$HOME/{CONFIG_DIR_NAME}/{fname}"',
        f'"$HOME/{LEGACY_CONFIG_DIR_NAME}/{fname}"',
    )
    return pointer, markers


def _run_marker_clause(subcommand: str, port: int) -> str:
    """Shell prelude that execs the gateway's recorded launcher for *port*.

    Probes, in priority order, the run-marker
    (``run/gateway-<port>.bin``, written by
    :func:`kiro_crew.instances.run_marker.write_marker`) under each candidate
    data home and ``exec``s the first launcher it names that is an executable
    file:

    1. ``$KIROCREW_HOME`` — an explicit override, if exported into this shell;
       else ``$HOME/<CONFIG_DIR_NAME>/run/gateway-<port>.home`` (``home`` then
       ``launcher`` lines, never eval'd): when that home holds the port's marker
       and the launcher is executable, it runs with ``KIROCREW_HOME`` set to that
       home. The pointed marker is only a liveness gate — that home is unfenced,
       so its marker is never read or run.
    2. ``$HOME/<CONFIG_DIR_NAME>`` — the current default data home.
    3. ``$HOME/<LEGACY_CONFIG_DIR_NAME>`` — the pre-move legacy home (older remotes).

    The default/legacy home segments are **interpolated from**
    :data:`kiro_crew.config.paths.CONFIG_DIR_NAME` /
    :data:`~kiro_crew.config.paths.LEGACY_CONFIG_DIR_NAME` — the same constants
    ``config_dir()`` (the marker *writer*) derives its default from — so reader
    and writer share one source of truth. A future data-home rename updates both
    sides from that single edit instead of leaving these shell literals to drift
    stale (which is precisely the read/write desync this whole mechanism guards).

    ``$HOME``/``$KIROCREW_HOME`` expand at remote-shell parse time; *port* is a
    bounded int (see :func:`_validate_port`) and the home segments are trusted
    module constants, so the path literals cannot inject shell syntax.

    Why the multi-home probe: the writer keys the marker off the gateway
    process's ``config_dir()``, which now defaults to ``~/.kiro/crew`` after the
    ``~/.kirocrew`` -> ``~/.kiro/crew`` data-home move. This prelude runs in the
    *remote* non-interactive SSH shell, which usually does NOT export
    ``KIROCREW_HOME`` — so a single ``${KIROCREW_HOME:-$HOME/.kirocrew}`` default
    (the pre-move literal) would read the wrong, now-empty legacy path on every
    migrated remote, miss the marker, and fall through to the blind candidate
    search (which lands on whatever ``~/.local/bin/kirocrew`` points at, e.g. an
    uninstalled worktree). Probing both the new default and the legacy home — and
    still honoring an explicit ``KIROCREW_HOME`` above both — restores the marker
    hit on migrated remotes while remaining a no-op on un-migrated ones. Falls
    through to the candidate search when no marker names an executable, so
    nothing regresses.
    """
    fname = f"run/gateway-{int(port)}.bin"
    pointer, markers = run_marker_words(port)
    homes = " ".join(markers)
    # The pointed home is not the default one, so a bare ``restart`` would miss this
    # gateway. Every ``restart`` form gets the port, its idle-gated one included.
    if subcommand == "restart" or subcommand.startswith("restart "):
        pointed = f"restart --port {int(port)}{subcommand[len('restart'):]}"
    else:
        pointed = subcommand
    return " ".join(
        [
            f'if [ -z "${{KIROCREW_HOME:-}}" ] && [ -f {pointer} ] && [ -r {pointer} ]; then',
            f"  __kh= __kp=; {{ IFS= read -r __kh; IFS= read -r __kp; }} 2>/dev/null < {pointer};",
            f'  if [ -n "${{__kp:-}}" ] && [ -x "$__kp" ] && [ -f "$__kh/{fname}" ]; then',
            f'    KIROCREW_HOME="$__kh" exec "$__kp" {pointed};',
            "  fi;",
            "fi;",
            f"for __mk in {homes}; do",
            '  [ -n "$__mk" ] || continue;',
            '  if [ -f "$__mk" ]; then',
            '    __kb="$(cat "$__mk" 2>/dev/null)";',
            '    if [ -n "$__kb" ] && [ -x "$__kb" ]; then',
            f'      exec "$__kb" {subcommand};',
            "    fi;",
            "  fi;",
            "done;",
        ]
    )


def custom_remote_bin(remote_bin: str) -> str | None:
    """The user's ``remote_bin`` as the remote shell spells it, or None for the candidate search.

    Empty and the default sentinel mean "try every candidate". A custom path has a
    leading ``~/`` rewritten to ``$HOME/``, because tilde does not expand inside the
    double quotes the path is embedded in. *remote_bin* must already be
    charset-validated.
    """
    if not remote_bin or remote_bin == DEFAULT_REMOTE_BIN:
        return None
    return re.sub(r"^~/", "$HOME/", remote_bin)


def build_remote_command(
    remote_bin: str,
    subcommand: str,
    candidates: tuple[str, ...] = REMOTE_BIN_CANDIDATES,
    *,
    marker_port: int | None = None,
) -> str:
    """Pick the remote command for the user's stored ``remote_bin`` (generic).

    Empty / default sentinel → candidate search (optionally run-marker-first when
    *marker_port* is given). Otherwise respect the custom path (``~/`` → ``$HOME/``)
    verbatim — an explicit ``remote_bin`` is the user's deliberate choice and is
    never overridden by the marker. *remote_bin* must already be charset-validated;
    *subcommand* is a fixed/validated literal.
    """
    expanded = custom_remote_bin(remote_bin)
    if expanded is None:
        return build_candidate_command(subcommand, candidates, marker_port=marker_port)
    return f'"{expanded}" {subcommand}'


def build_remote_token_command(
    remote_bin: str,
    candidates: tuple[str, ...] = REMOTE_BIN_CANDIDATES,
    ttl: str | None = None,
    port: int | None = None,
    embed_parent_port: int | None = None,
    embed_forward_port: int | None = None,
) -> str:
    """Pick the remote command for the user's stored ``remote_bin``.

    Empty / default sentinel → try every candidate in order. Otherwise respect
    the customization, rewriting a leading ``~/`` to ``$HOME/`` (tilde does not
    expand inside double quotes) so kiro-cli resolves over SSH. *remote_bin*
    must already be charset-validated by the caller.

    *embed_forward_port* is the local port of this gateway's forward to the crew,
    where its pane loads. It travels as ``KIROCREW_EMBED_FORWARD_PORT`` rather than
    as a flag because a crew whose CLI predates the claim would refuse an unknown
    flag and fail the mint; it ignores the variable, and its token then
    carries no forward claim (``apps/pane_ports.py``). Sent only beside a parent
    port, the claim it pairs with.
    """
    if ttl is not None:
        ttl = _validate_ttl(ttl)
    port = _validate_port(port)
    embed_parent_port = _validate_port(embed_parent_port)
    embed_forward_port = _validate_port(embed_forward_port) if embed_parent_port else None
    prefix = (
        f"KIROCREW_EMBED_FORWARD_PORT={embed_forward_port}; " "export KIROCREW_EMBED_FORWARD_PORT; "
        if embed_forward_port
        else ""
    )
    return prefix + build_remote_command(
        remote_bin,
        _token_subcommand(ttl, port, embed_parent_port),
        candidates,
        # Prefer the marker the gateway on this port wrote (its own venv) over the
        # blind PATH candidate search — keyed by the same port the mint targets.
        marker_port=port,
    )


def _build_ssh_argv(
    ssh_host: str, remote_command: str, *, connect_timeout_secs: float = 10.0
) -> list[str]:
    """Build the local ``ssh`` argv (no local shell) to run *remote_command*.

    ``BatchMode=yes`` fails fast instead of hanging on an interactive password
    prompt; ``ConnectTimeout`` bounds the TCP connect (and, on OpenSSH >= 8.6,
    the banner/KEX exchange — which is where a slow ProxyCommand spends its
    time, so the mint passes its own configurable budget here instead of the
    10s fail-fast default). ``-n`` redirects ssh's own stdin from the null
    device: every caller here runs a remote command and none of them writes the
    child's stdin, and an inherited console-less stdin keeps the channel open
    after the remote command exits (notably through a ``ProxyCommand``), so ssh
    waits for an EOF that never arrives. ``-T`` never asks for a terminal: no
    caller here is interactive, and a user's ``RequestTTY yes`` otherwise
    prints "Pseudo-terminal will not be allocated" first on stderr, which then
    reads as the failure reason.
    ``ClearAllForwardings=yes`` drops any ``LocalForward``/``RemoteForward``/
    ``DynamicForward`` the user's ssh_config sets for the host: with one, this
    one-shot ssh would bind that port whenever it is free, wait after the
    remote command exits for the connections riding it, and be killed at the
    caller's timeout with all of them. No caller here wants a forward.
    The connection-sharing option set to ``no`` keeps this ssh from starting a
    shared background connection: that one would leave its ``ProxyCommand`` in
    this ssh's process group, which the leader of :func:`under_group_leader`
    signals once this ssh exits. Joining a shared connection the user already
    has open still works.
    ``ssh_host`` is validated by the caller (registry / tunnel manager) before
    reaching here.
    The remote command goes last as ``sh -c '<command>'`` (:func:`_under_sh`):
    sshd runs it through the remote user's login shell, and every command built
    here is POSIX ``sh``, which a fish login shell refuses.
    """
    return [
        "ssh",
        "-n",
        "-T",
        "-o",
        "BatchMode=yes",
        "-o",
        f"ConnectTimeout={max(1, round(connect_timeout_secs))}",
        "-o",
        "AddressFamily=inet",
        "-o",
        "ClearAllForwardings=yes",
        "-o",
        "ControlMaster=no",  # wokeignore:rule=master
        ssh_host,
        _under_sh(remote_command),
    ]


def _under_sh(command: str) -> str:
    """``sh -c <command>``, quoted so a POSIX shell and fish read the same word.

    The text goes in single quotes. Its ``'`` and ``\\`` go in double quotes
    instead, because fish reads ``\\'`` and ``\\\\`` as escapes even inside
    single quotes, where ``sh`` reads every character literally.
    """
    quoted = command.replace("'", "'\"'\"'").replace("\\", "'\"\\\\\"'")
    return f"sh -c '{quoted}'"


#: The :func:`resolve_ssh_bin` answers this process has logged.
_SSH_BIN_LOGGED: set[str] = set()


def resolve_ssh_bin() -> str:
    """Resolve ``ssh`` against the INHERITED ``PATH``, or return the bare name.

    Only the inherited ``PATH`` is searched — the exact set the bare ``"ssh"``
    argv head already executed from — so this changes WHICH binary runs in no
    case. Its purpose is to make the head absolute, which is what lets
    :func:`kiro_crew.deploy.engine.tool_spawn_env` widen the child's ``PATH``
    for the ``ProxyCommand`` it will run. A miss returns the bare name, which that
    helper leaves unwidened, so a host with no ``ssh`` on ``PATH`` fails exactly
    as before rather than exec'ing one found only in the widened dirs.

    Scans the filesystem: call it off the event loop (:func:`ssh_spawn_argv_env`
    is the sync unit meant for ``asyncio.to_thread``).

    Logs which file it found (:mod:`kiro_crew.program_resolution`) once per
    process per distinct answer, so a log shows the ssh client that ran.
    """
    env_path = os.environ.get("PATH", "")
    found = shutil.which("ssh", path=env_path) if env_path else None
    head = found or "ssh"
    if head not in _SSH_BIN_LOGGED:
        _SSH_BIN_LOGGED.add(head)
        via = path_via("ssh", found, env_path)
        logger.info("ssh client %s", resolution_record("ssh", found, via))
    return head


def ssh_spawn_argv_env(argv: list[str]) -> tuple[list[str], dict[str, str]]:
    """The ``(argv, env)`` to spawn an ``ssh`` argv built by this package with.

    ``ssh`` itself sits in the system bin dir, but a host routed through a
    ``~/.ssh/config`` ``ProxyCommand`` runs that command under the ssh child's
    ``PATH`` — and a GUI-launched gateway's is launchd's minimal one, where the
    ``session-manager-plugin`` an SSM-based proxy looks
    up by name is not. So the head is resolved absolutely and the env is the
    same :func:`~kiro_crew.deploy.engine.tool_spawn_env` the SSM transport's
    ``aws`` child gets: one widening rule for both transports.

    Every ssh spawn site (tunnel, token mint, remote restart, diagnostics probes)
    goes through this, so none of them can be the one that still fails. Each call
    re-checks ``session-manager-plugin`` and ``aws``, which a ProxyCommand runs by
    name, so the PATH leaves out a dir whose copy is refused and takes it back once
    that copy passes. Scans the filesystem; call it via ``asyncio.to_thread`` from
    async code.
    """
    head = resolve_ssh_bin() if argv[0] == "ssh" else argv[0]
    refresh_aws_tool_trust()
    return [head, *argv[1:]], tool_spawn_env(head)


#: The POSIX shell the ssh group leader runs in. Fixed and absolute, so the
#: leader is never looked up on a PATH.
_LEADER_SHELL = "/bin/sh"

#: ``$0`` of the leader shell, so a process listing names what it is.
_LEADER_NAME = "ssh-group-leader"

# The leader: runs ssh ("$@") as its child and waits. Every signal it sends goes
# to its own process group (``kill -TERM 0``), never to a pid it remembered: it
# is alive and leads that group whenever it signals, so the group id cannot
# have gone to another process, while ssh's own pid can be reused the moment
# ssh is reaped. A SIGTERM sent to the leader alone is passed on that way (the
# leader stops listening for TERM first, so its own signal cannot loop back) and
# the wait resumes. Once ssh has exited, the leader SIGTERMs the group once more,
# which reaches ssh's ProxyCommand and whatever that started, and exits with
# ssh's status. A second ``wait`` on a reaped ssh answers 127, which never
# replaces the status the first one read.
# Errexit is turned off so a failing ssh cannot skip the cleanup.
_LEADER_SCRIPT = (
    "set +e; "
    "t=0; trap 't=1; trap \"\" TERM; kill -TERM 0 2>/dev/null' TERM; "
    '"$@" & c=$!; '
    'while :; do t=0; wait "$c"; s=$?; '
    '[ "$s" = 127 ] && [ -n "${rc+x}" ] && break; rc=$s; '
    '[ "$t" = 1 ] || break; done; '
    "trap '' TERM; kill -TERM 0 2>/dev/null; "
    'exit "$rc"'
)


# The same leader for a caller that writes ssh's stdin. An asynchronous list in
# a shell without job control reads ``/dev/null``, so the caller's stdin is first
# copied to fd 3 and handed to the backgrounded ssh explicitly.
_LEADER_SCRIPT_STDIN = "exec 3<&0; " + _LEADER_SCRIPT.replace(
    '"$@" & c=$!; ', '"$@" <&3 3<&- & c=$!; '
)

# The leader for an ssh that may start a shared connection (``ControlMaster=auto`` with  # wokeignore:rule=master
# ``ControlPersist``): the connection's background process keeps the ``ProxyCommand`` this
# ssh started, which stays in the leader's group, and ends it itself when it exits. So the
# group is signalled after ssh exits only when ssh exited 255, when no connection was made
# and nothing owns the proxy.
_FINAL_TERM = "trap '' TERM; kill -TERM 0 2>/dev/null; "
_SHARED_FINAL_TERM = "trap '' TERM; [ \"$rc\" = 255 ] && kill -TERM 0 2>/dev/null; "


def _leader_script(keep_stdin: bool, shared: bool) -> str:
    script = _LEADER_SCRIPT_STDIN if keep_stdin else _LEADER_SCRIPT
    return script.replace(_FINAL_TERM, _SHARED_FINAL_TERM) if shared else script


def under_group_leader(
    argv: list[str], *, keep_stdin: bool = False, shared: bool = False
) -> list[str]:
    """*argv* (an ssh command line) run under a POSIX shell that ends what ssh leaves.

    ssh runs a host's ``ProxyCommand`` in ssh's own process group, and on exit
    sends it only SIGHUP. A proxy that ignores SIGHUP keeps running under init:
    one more for every failed mint, probe or tunnel start during an outage. The
    leader (:data:`_LEADER_SCRIPT`) outlives ssh and SIGTERMs the group while it
    still holds the group id, so the signal can only reach this ssh's leftovers.
    The caller spawns the result with ``start_new_session`` so the leader leads
    a group of its own.

    shortcut: a proxy that also ignores SIGTERM, or one that ``setsid``s out of
    the group, is still left behind; upgrade to a SIGKILL pass if one shows up.

    Off POSIX *argv* is returned unchanged: there is no ``/bin/sh`` and no
    process group to lead. So is an *argv* whose head is not an absolute path
    to an executable file (a bare ``ssh`` that :func:`resolve_ssh_bin` found
    nowhere): spawning it raises the ``OSError`` callers read as "no ssh
    client", where under the leader it would be the shell's exit 127, which a
    remote command that is not found also exits with.

    With *shared* (an ssh that may start a shared connection) the leader signals the group
    after ssh exits only on an exit of 255 (:func:`_leader_script`).
    """
    if not platform_compat.IS_POSIX:
        return list(argv)
    head = argv[0] if argv else ""
    if not (os.path.isabs(head) and os.path.isfile(head) and os.access(head, os.X_OK)):
        return list(argv)
    return [_LEADER_SHELL, "-c", _leader_script(keep_stdin, shared), _LEADER_NAME, *argv]


async def spawn_one_shot_ssh(
    argv: list[str],
    env: dict[str, str],
    *,
    stdin: int | None = None,
    stdout: int | None = asyncio.subprocess.PIPE,
    stderr: int | None = asyncio.subprocess.PIPE,
    keep_stdin: bool = False,
) -> asyncio.subprocess.Process:
    """Spawn a one-shot ssh run (mint, remote run, probe) under its group leader.

    *argv* and *env* come from :func:`ssh_spawn_argv_env`, so the ssh head and
    the ``PATH`` are the ones resolved for ssh itself. Pass *keep_stdin* when the
    caller writes a request to ssh's stdin: without it ssh reads ``/dev/null``.
    """
    return await asyncio.create_subprocess_exec(
        *under_group_leader(argv, keep_stdin=keep_stdin),
        stdin=stdin,
        stdout=stdout,
        stderr=stderr,
        env=env,
        start_new_session=platform_compat.IS_POSIX,
    )


class _HeadAndTail:
    """One pipe's first and last ``_KEPT_PIPE_BYTES``; the middle is dropped."""

    def __init__(self) -> None:
        self.head = bytearray()
        self.tail = bytearray()
        self.dropped = False
        # Whether each cut fell inside a word: the byte after the head, and the
        # last byte dropped before the tail, are not whitespace.
        self.head_split: bool | None = None
        self.tail_split = False

    def keep(self, chunk: bytes) -> None:
        room = _KEPT_PIPE_BYTES - len(self.head)
        if room > 0:
            self.head += chunk[:room]
            chunk = chunk[room:]
        if chunk and self.head_split is None:
            self.head_split = chunk[0] not in _WORD_ENDS
        self.tail += chunk
        over = len(self.tail) - _KEPT_PIPE_BYTES
        if over > 0:
            self.tail_split = self.tail[over - 1] not in _WORD_ENDS
            del self.tail[:over]
            self.dropped = True

    def whole_head(self) -> bytearray:
        """The head without the word its cut split."""
        if self.head_split:
            return self.head[: max(self.head.rfind(bytes([c])) for c in _WORD_ENDS) + 1]
        return self.head

    def stdout_tail(self) -> str:
        """The text the stdout tail is shown from: never bytes before a gap."""
        data = self.tail if self.dropped else self.head + self.tail
        return data.decode("utf-8", "replace")

    def token(self) -> str:
        """The ``kirocrew token`` value: a left cut leaves only whole values."""
        token = parse_token_from_stdout(self.stdout_tail())
        if self.dropped and not token:
            # The head's right cut can truncate a token value; the tail ends at EOF.
            return parse_token_from_stdout(self.whole_head().decode("utf-8", "replace"))
        return token

    def joined(self) -> bytes:
        """Head and tail, split words dropped, for substring checks; never shown."""
        if not self.dropped:
            return bytes(self.head + self.tail)
        head, tail = self.whole_head(), self.tail
        if self.tail_split:
            starts = [i for i in (tail.find(bytes([c])) for c in _WORD_ENDS) if i >= 0]
            tail = tail[min(starts) + 1 :] if starts else bytearray()
        # The marker goes on a line of its own, so no line-based reader (the
        # token parser, the benign-noise filter) reads it as part of another.
        sep = b"\n" if head and head[-1] not in _LINE_ENDS else b""
        return bytes(head) + sep + _MIDDLE_DROPPED.encode() + b"\n" + bytes(tail)


async def communicate_capped(proc: asyncio.subprocess.Process) -> tuple[_HeadAndTail, _HeadAndTail]:
    """``proc.communicate()`` for a one-shot ssh run, keeping a bounded part of each pipe.

    Both pipes are drained at once, as ``communicate`` drains them, so a child
    that fills one while the other is read cannot deadlock. Each keeps its first
    and last ``_KEPT_PIPE_BYTES`` (:class:`_HeadAndTail`). A cancel (the caller's
    ``wait_for`` timing out) stops the reads, so the caller's reap is the only
    reader left on the pipes.
    """
    streams = (getattr(proc, "stdout", None), getattr(proc, "stderr", None))
    kept = (_HeadAndTail(), _HeadAndTail())
    if not any(isinstance(s, asyncio.StreamReader) for s in streams):
        # No pipe reader to bound (a stand-in process): its own communicate.
        for pipe, data in zip(kept, await proc.communicate()):
            if data:
                pipe.keep(data)
        return kept

    async def drain(stream: Any, pipe: _HeadAndTail) -> None:
        if not isinstance(stream, asyncio.StreamReader):
            return
        while chunk := await stream.read(_PIPE_CHUNK_BYTES):
            pipe.keep(chunk)

    tasks = [asyncio.ensure_future(drain(s, k)) for s, k in zip(streams, kept)]
    try:
        await asyncio.gather(*tasks)
    except BaseException:
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        raise
    await proc.wait()
    return kept


def popen_one_shot_ssh(
    argv: list[str],
    env: dict[str, str],
    *,
    keep_stdin: bool = False,
    stderr: Any = None,
    shared: bool = False,
) -> "subprocess.Popen[bytes]":
    """:func:`spawn_one_shot_ssh` for a blocking caller: the same argv, env and leader.

    For the attach lane's pod transport (``cloud/ssh_pod_transport.py``), whose calls
    are synchronous. stdout is a pipe; stdin is one when *keep_stdin* is set, else the
    null device; *stderr* is a pipe unless the caller passes a file. *shared* is
    :func:`under_group_leader`'s. Raises ``OSError`` when no ssh client can be started.
    """
    return subprocess.Popen(
        under_group_leader(argv, keep_stdin=keep_stdin, shared=shared),
        stdin=subprocess.PIPE if keep_stdin else subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE if stderr is None else stderr,
        env=env,
        start_new_session=platform_compat.IS_POSIX,
    )


# stderr phrases meaning the ``ProxyCommand`` could not find a program it runs:
# SSM-based proxies' own "plugin missing" wording, a POSIX shell's
# "not found" for a ProxyCommand whose first word is not on the PATH ssh gave it
# (bash/zsh: "command not found"; dash/bash `exec`: "exec: foo: not found"), and
# Windows OpenSSH's, which spawns the ProxyCommand without a shell. Not its
# "CreateProcessW failed error:2" line: that is also a prefix of error:225.
PROXY_TOOL_MISSING_SIGNALS: tuple[str, ...] = (
    "session-manager-plugin is not installed",
    "sessionmanagerplugin is not found",
    "command not found",
    ": not found",
    "posix_spawnp: no such file or directory",
)
#: A shell's line for a ProxyCommand program given by a path that does not exist: bash's
#: ``bash: line 1: /opt/x: No such file or directory`` and zsh's
#: ``zsh:1: no such file or directory: /opt/x``. Only a shell's line: ssh's own warnings
#: (an identity file not found) name the same error too.
PROXY_TOOL_ABSENT = re.compile(
    r"^(?:/[\w./-]*/)?(?:ba|z|k|da)?sh(?::\d+)?: (?:.*: )?no such file or directory",
    re.IGNORECASE | re.MULTILINE,
)

# The PATH is named in the message so the reader can see what was searched; a
# very long one keeps its tail, where the widened dirs are appended.
_PATH_IN_MESSAGE_CHARS = 400


def proxy_tool_missing_message(child_path: str) -> str:
    """Operator-facing cause for a ``ProxyCommand`` whose program was not found.

    Names the ``PATH`` the ssh child actually had, because the failure only
    happens when that differs from the user's terminal (a GUI-launched gateway),
    and "run setup again" cannot fix a binary that is installed but not on it.
    """
    shown = child_path or "<empty>"
    if len(shown) > _PATH_IN_MESSAGE_CHARS:
        shown = "…" + shown[-_PATH_IN_MESSAGE_CHARS:]
    return (
        "a program your ssh config's ProxyCommand runs was not found on the PATH "
        f"the gateway gave ssh ({shown}); install it or make it reachable from that "
        "PATH (e.g. start the gateway from a terminal), then reconnect"
    )


# How a ProxyCommand's stderr names the plugin: its own "is not installed", the AWS
# CLI's "SessionManagerPlugin is not found", or a shell's "not found" for it.
_PLUGIN_NAMES = ("session-manager-plugin", "sessionmanagerplugin")


def refused_plugin_message() -> str:
    """The refused ``session-manager-plugin``'s file, reason and fix, or "" if none is refused.

    Walks the install dirs: call it off the event loop.
    """
    if cloud_ssm.session_manager_plugin_refusal() is None:
        return ""
    return cloud_ssm.session_manager_plugin_unavailable_message("connect again")


def left_off_plugin_message() -> str:
    """The accepted ``session-manager-plugin`` a child run by name does not find, or "".

    The plugin is installed, but the gateway leaves its folder off the PATH it gives
    its aws and ssh children: the folder check refuses that folder, or another tool
    refused in it keeps it off. The message names the file, that folder and why.
    Walks the install dirs: call it off the event loop.
    """
    left_off = cloud_ssm.session_manager_plugin_left_off()
    if left_off is None:
        return ""
    return cloud_ssm.session_manager_plugin_left_off_message(left_off)


class RefusedAws(NamedTuple):
    """A refused ``aws``: the dir it keeps off the ssh child's PATH, and the message.

    ``programs`` names the executables in that dir, read when the refusal is, so
    the error path on the event loop does not touch the filesystem.
    """

    directory: str
    message: str
    programs: frozenset[str] = frozenset()


_NO_REFUSED_AWS = RefusedAws("", "")


def _executables_in(directory: str) -> frozenset[str]:
    """The names ``shutil.which(name, path=directory)`` finds in *directory*, lowercased
    to match the lowercased stderr they are compared with."""
    try:
        with os.scandir(directory) as entries:
            found = [
                entry.name.lower()
                for entry in entries
                if shutil.which(entry.name, path=directory) is not None
            ]
    except OSError:
        return frozenset()
    if os.name == "nt":
        # A shell names ``foo`` for ``foo.exe``: keep the stem too.
        found += [os.path.splitext(name)[0] for name in found]
    return frozenset(found)


# The program a shell names when a ProxyCommand's first word is not on its PATH:
# dash/bash ``exec: foo: not found``, bash ``foo: command not found``, zsh
# ``command not found: foo``.
_MISSING_PROGRAM_RES = (
    re.compile(r"([\w.+-]+): (?:command )?not found"),
    re.compile(r"command not found: ([\w.+-]+)"),
)


def refused_aws_message() -> RefusedAws:
    """The refused ``aws``'s dir, and its file, reason and fix; empty if none is refused.

    A refused ``aws`` keeps its whole install dir off the ssh child's PATH, so a
    ProxyCommand program in that dir is not found either. Reads what the last
    ``ssh_spawn_argv_env`` sweep recorded, waiting for the trust lock a sweep holds,
    and for an ownership refusal reads every folder on the way to name each one the
    check refuses: call it off the event loop.
    """
    refusal = refused_aws_tool("aws")
    if refusal is None:
        return _NO_REFUSED_AWS
    directory = os.path.dirname(refusal.path)
    refused_list = cloud_ssm.refused_components_sentence(refusal.path, refusal.reason)
    return RefusedAws(
        directory,
        f"aws is installed at {refusal.path} but was refused: {refusal.reason}.{refused_list} "
        "The gateway leaves that folder off ssh's PATH, so a program the ProxyCommand "
        f"runs from it is not found. {cloud_ssm.refusal_next_step(refusal.reason)}",
        _executables_in(directory),
    )


def _missing_program_names(stderr: str) -> set[str]:
    """The programs *stderr* says were not found."""
    names = {m.group(1) for pattern in _MISSING_PROGRAM_RES for m in pattern.finditer(stderr)}
    if any(name in stderr for name in _PLUGIN_NAMES):
        names.add("session-manager-plugin")
    return names


def refused_plugin_folder(refused_plugin: str) -> RefusedAws:
    """The refused plugin's dir, for a program beside it; empty if none is refused.

    *refused_plugin* is :func:`refused_plugin_message`. A refused plugin keeps its
    whole dir off the ssh child's PATH, so another ProxyCommand program in that dir
    is not found either. Waits for the trust lock: call it off the event loop.
    """
    if not refused_plugin:
        return _NO_REFUSED_AWS
    refusal = refused_aws_tool("session-manager-plugin")
    if refusal is None:
        return _NO_REFUSED_AWS
    directory = os.path.dirname(refusal.path)
    return RefusedAws(
        directory,
        f"the gateway leaves {directory} off ssh's PATH because the "
        "session-manager-plugin in it was refused, so a program the ProxyCommand "
        f"runs from it is not found. {refused_plugin}",
        _executables_in(directory),
    )


def left_off_plugin_folder(refused_plugin: str) -> RefusedAws:
    """The accepted plugin's dir when the folder check keeps it off ssh's PATH; else empty.

    *refused_plugin* is :func:`refused_plugin_message`: a refused plugin has no
    accepted copy, so this is empty then. A dir left off for a refused ``aws`` in it
    is :func:`refused_aws_message`'s. Any ProxyCommand program in the dir is not
    found, the plugin and ``aws`` alike. Walks the install dirs: call it off the
    event loop.
    """
    if refused_plugin:
        return _NO_REFUSED_AWS
    left_off = cloud_ssm.session_manager_plugin_left_off()
    if left_off is None or not left_off.folder_refused:
        return _NO_REFUSED_AWS
    directory = left_off.directory
    return RefusedAws(
        directory,
        f"the gateway leaves {directory} off ssh's PATH ({left_off.reason}), so a program "
        "the ProxyCommand runs from it by name is not found, session-manager-plugin at "
        f"{left_off.path} included. To fix it, ask the administrator of the computer that "
        f"runs the gateway to {cloud_ssm.left_off_step('that folder')}",
        _executables_in(directory),
    )


def _refusal_hides(stderr: str, child_path: str, refused: RefusedAws) -> bool:
    """True when the refused tool's dir is off *child_path* and holds a program
    *stderr* says was not found: only then is that refusal the cause."""
    if not refused.message:
        return False
    on_path = {os.path.normcase(p) for p in child_path.split(os.pathsep) if p}
    if os.path.normcase(refused.directory) in on_path:
        return False
    return not refused.programs.isdisjoint(_missing_program_names(stderr))


def proxy_tool_missing_cause(
    stderr: str,
    child_path: str,
    refused_plugin: str,
    refused_aws: RefusedAws = _NO_REFUSED_AWS,
    refused_plugin_dir: RefusedAws = _NO_REFUSED_AWS,
) -> str:
    """The cause to report when a ProxyCommand could not find a program it runs.

    That is *refused_plugin* (:func:`refused_plugin_message`) when it is set and *stderr*
    names the plugin. Else it is the message of *refused_plugin_dir*
    (:func:`refused_plugin_folder` or :func:`left_off_plugin_folder`) or *refused_aws*
    (:func:`refused_aws_message`) whose dir is off *child_path* and holds the missing
    program. Else it is the PATH the child searched (:func:`proxy_tool_missing_message`).
    """
    low = stderr.lower()
    if refused_plugin and any(name in low for name in _PLUGIN_NAMES):
        return refused_plugin
    for refused in (refused_plugin_dir, refused_aws):
        if _refusal_hides(low, child_path, refused):
            return refused.message
    return proxy_tool_missing_message(child_path)


def with_proxy_output(cause: str, refused_plugin: str, output: str) -> str:
    """*cause* (:func:`proxy_tool_missing_cause`), then the ProxyCommand's own *output*.

    Not when the cause is *refused_plugin* itself: the proxy's output is then its
    own "not installed, run setup" line, which contradicts the refusal and whose
    setup reinstalls the refused file, so it goes to the log at warning level,
    where a cause read wrongly from it can still be checked.
    """
    if refused_plugin and cause == refused_plugin:
        logger.warning("ProxyCommand output behind a refused session-manager-plugin: %s", output)
        return cause
    return f"{cause}: {output}"


async def _redacted_stderr(
    pipe: _HeadAndTail, *, keep_end: bool, limit: int = _OUTPUT_SCAN_CHARS
) -> str:
    """ssh's stderr, without its benign advisory lines, redacted and then cut to
    its last (*keep_end*) or first *limit* characters.

    Redacting before the cut keeps a secret's label and context in view. A
    stderr whose middle was dropped shows only the safe prefix of its head plus
    a note. The missing bytes could identify a secret on either side of the
    gap, so neither the pending suffix nor the tail is shown. The text is at most ``_KEPT_PIPE_BYTES``
    per side, and the scan runs off the event loop: the redactors cost ~1s per MB
    and ``re`` holds the GIL.
    """
    data = pipe.whole_head() if pipe.dropped else pipe.head + pipe.tail
    text = _strip_benign_ssh_noise(data.decode("utf-8", "replace"))
    redact_text = StreamRedactor().feed if pipe.dropped else redact
    safe = await asyncio.to_thread(redact_text, text) if text else ""
    kept = safe[-limit:] if keep_end else safe[:limit]
    if pipe.dropped:
        return (kept + "\n<rest of stderr omitted>").lstrip("\n")
    return kept


def _redacted_output_tail(stdout: str, limit: int = _OUTPUT_TAIL_CHARS) -> str:
    """Return a token-stripped, credential-redacted tail of *stdout*.

    Why this exists: ``kirocrew token`` on a remote that predates the
    stdout->stderr split prints its failure reasons (``❌ Could not reach gateway
    on port 5476: ...``) to **stdout**, so an error built only from stderr came
    back as ``<no stderr>`` and the operator had to SSH in to learn why. Carrying
    a stdout tail makes the real reason travel with the exception.

    Why stripping is mandatory: unlike stderr, stdout is the one stream that
    *does* carry the minted JWT on success. This tail is only ever built on a
    failure path, but a partially-successful remote (URL printed, then a
    non-zero exit) could still put a live credential in it. The generic
    credential/exfil redactors run FIRST: the exfiltration-URL pass keys on the
    token-bearing URL shape, so scrubbing the token value first would disarm it
    and let a suspicious destination survive. The token-specific
    ``_TOKEN_RE`` / ``_JWT_RE`` substitutions run AFTER as belt-and-suspenders
    for token shapes the generic passes miss. The result is truncated to the
    last *limit* chars (the tail, because the reason is the last thing printed).

    Why the scan is bounded: the scrubbers cost ~1s per MB of stdout and `re`
    holds the GIL, so scanning an unbounded remote payload stalls the gateway's
    event loop (13s measured on 13MB). Only the last ``_OUTPUT_SCAN_CHARS`` are
    scanned. That slice can land mid-run, which would show the regexes a
    *fragment* of a secret and let its suffix survive into the tail — so the run
    touching the window's left edge is dropped when it is long enough to have
    been clipped out of one. A reason printed inside such an over-long unbroken
    run is sacrificed with it; a reason on its own line (what remotes actually
    print) is unaffected.
    """
    if not stdout:
        return ""
    window = stdout
    if len(window) > _OUTPUT_SCAN_CHARS:
        window = _CLIPPED_RUN_RE.sub(_CLIPPED_MARKER, window[-_OUTPUT_SCAN_CHARS:], count=1)
    safe = redact(window)
    safe = _TOKEN_RE.sub(lambda m: m.group(0)[0] + "token=<redacted>", safe)
    safe = _JWT_RE.sub("<redacted>", safe)
    return safe.strip()[-limit:]


def output_tail_keeps(text: str) -> bool:
    """Whether :func:`_redacted_output_tail` returns *text* exactly as it is.

    For a remote CLI deciding what it may print on stdout for this hub to read:
    a line that the tail's length or redaction would change could take the
    lines after it with it.
    """
    return _redacted_output_tail(text) == text


def _with_stdout_tail(primary: str, safe_stdout: str) -> str:
    """Append the redacted stdout tail to *primary* when there is one.

    Keeps the original single-stream message shape for modern remotes (which
    print their reasons to stderr) and only widens the message when stdout
    actually carried something — i.e. on an older remote.
    """
    return f"{primary} | stdout tail: {safe_stdout}" if safe_stdout else primary


async def mint_remote_token(
    ssh_host: str,
    *,
    remote_bin: str = "",
    ttl: str = "20h",
    remote_port: int | None = None,
    embed_parent_port: int | None = None,
    embed_forward_port: int | None = None,
    timeout_secs: float = _DEFAULT_MINT_TIMEOUT_SECS,
) -> str:
    """SSH to *ssh_host*, run ``kirocrew token``, and return the parsed JWT.

    *remote_port* is passed to ``kirocrew token --port`` so the remote mint
    targets the gateway the instance actually runs on (not the default 7777).

    *embed_parent_port* is passed to ``kirocrew token --embed-parent-port`` so the
    minted token authorizes the parent (embedding) dashboard's loopback origin as
    a CSP frame-ancestor — how the embedded pane renders across ports.
    *embed_forward_port* names the local port the pane loads on
    (:func:`build_remote_token_command`).

    Raises :class:`TokenMintError` on connection failure, a non-zero remote
    exit, a timeout, or if no token can be parsed from stdout. The token itself
    is never logged.
    """
    ttl = _validate_ttl(ttl)
    remote_command = build_remote_token_command(
        remote_bin,
        ttl=ttl,
        port=remote_port,
        embed_parent_port=embed_parent_port,
        embed_forward_port=embed_forward_port,
    )
    argv, env = await asyncio.to_thread(
        ssh_spawn_argv_env,
        _build_ssh_argv(ssh_host, remote_command, connect_timeout_secs=timeout_secs),
    )
    logger.info("Minting token on %s (ttl=%s)", ssh_host, ttl)  # no token in logs

    try:
        proc = await spawn_one_shot_ssh(argv, env)
    except OSError as e:
        raise TokenMintError(f"failed to spawn ssh for {ssh_host}: {e}") from e

    try:
        stdout_b, stderr_b = await asyncio.wait_for(communicate_capped(proc), timeout=timeout_secs)
    except asyncio.TimeoutError as e:
        await kill_and_reap(proc)
        raise TokenMintError(
            f"timed out minting token on {ssh_host} after {timeout_secs}s; ssh had not "
            f"returned the token when the budget ran out. If the host is reached "
            f"through a jump host or proxy, the mint pays that handshake again; "
            f"otherwise the host may not be answering. {_mint_timeout_advice(timeout_secs)}"
        ) from e
    except asyncio.CancelledError:
        # A cancelled mint (an instance edit, a gateway shutdown) has no one
        # left to store its token, so ssh is stopped like a timed-out one.
        await kill_and_reap(proc)
        raise

    # stderr is proxy-controlled (WSSH banner etc.); redact credentials/exfil URLs
    # before surfacing it in an exception that may reach logs/status. The token
    # only ever appears on stdout, never stderr. ssh's benign advisory lines
    # (known-hosts, post-quantum KEX) go first, as on the tunnel's exit path, so
    # they cannot stand in for the real reason.
    safe_stderr = await _redacted_stderr(stderr_b, keep_end=True)

    if proc.returncode != 0:
        # stderr may carry the "binary not found" diagnostic — safe to log; it
        # never contains the token (token only ever appears on stdout).
        # Belt-and-suspenders for older remotes: pre-fix `kirocrew token` printed
        # its failure reasons to STDOUT, so a stderr-only error message degraded
        # to a useless "<no stderr>". The tail is built HERE, inside the failure
        # branch, so the "only ever built on a failure path" invariant that
        # _redacted_output_tail documents is enforced by control flow rather than
        # merely asserted — the success path never touches stdout holding a token.
        detail = _with_stdout_tail(
            safe_stderr or "<no stderr>", _redacted_output_tail(stdout_b.stdout_tail())
        )
        # 255 is ssh's OWN failure status. A remote command that is not found
        # exits 127 with the same "command not found" wording from the REMOTE
        # shell, which is not a ProxyCommand problem and must not be named one.
        # The same gate keeps a remote shell's "Permission denied" (126, a
        # launcher it cannot execute) from reading as a refused sign-in.
        stderr = stderr_b.joined().decode("utf-8", "replace")
        low = stderr.lower()
        # ssh's own refusal names the methods it tried, "Permission denied
        # (publickey)", and an expired certificate ends in the same line. A bare
        # "Permission denied", or one followed by "(os error 13)", is a ProxyCommand
        # that could not run, and a stray "publickey" or "certificate has expired"
        # can come from a verbose log or a proxy's TLS, none of which a new key fixes.
        if proc.returncode == 255 and is_ssh_auth_refusal(_strip_benign_ssh_noise(stderr).lower()):
            raise SshAuthRefusedError(
                f"remote token mint on {ssh_host} exited {proc.returncode}: {detail}"
            )
        if proc.returncode == 255 and any(sig in low for sig in PROXY_TOOL_MISSING_SIGNALS):
            refused = await asyncio.to_thread(refused_plugin_message)
            # Off the loop too: it waits for the trust lock a sweep may hold.
            refused_aws = await asyncio.to_thread(refused_aws_message)
            plugin_dir = await asyncio.to_thread(refused_plugin_folder, refused)
            if not plugin_dir.message:
                plugin_dir = await asyncio.to_thread(left_off_plugin_folder, refused)
            cause = proxy_tool_missing_cause(
                low, env.get("PATH", ""), refused, refused_aws, plugin_dir
            )
            detail = with_proxy_output(cause, refused, detail)
        raise TokenMintError(f"remote token mint on {ssh_host} exited {proc.returncode}: {detail}")

    token = stdout_b.token()
    if not token:
        detail = _with_stdout_tail(
            f"stderr: {safe_stderr or '<none>'}", _redacted_output_tail(stdout_b.stdout_tail())
        )
        raise TokenMintError(f"could not parse a token from {ssh_host} output ({detail})")
    return token


async def run_remote_kirocrew(
    ssh_host: str,
    subcommand: str,
    *,
    remote_bin: str = "",
    marker_port: int | None = None,
    timeout_secs: float = 60.0,
    connect_timeout_secs: float = 10.0,
    stdout_tail: bool = False,
) -> tuple[int, str]:
    """Run ``kirocrew <subcommand>`` on *ssh_host* over SSH.

    Generic runner for non-token subcommands such as ``restart``. Returns
    ``(returncode, combined_stderr_tail)``; -1 on spawn failure / timeout.
    ``ssh_host`` must be validated by the caller; *subcommand* is a fixed
    literal (never raw user input). Never returns or logs secrets.

    *marker_port* — when the caller knows the remote dashboard port, pass it so
    this resolves the running gateway's own launcher via the run-marker first
    (same fix as token mint), instead of the blind PATH candidate search. This
    is what makes the dashboard "restart remote" action work on a host whose
    ``~/.local/bin/kirocrew`` points at an uninstalled worktree.

    *connect_timeout_secs* — this is the same one-shot ssh-exec shape as
    :func:`mint_remote_token`, so it pays the same proxy handshake cost on
    CONNECT (OpenSSH >= 8.6 counts banner/KEX against ``ConnectTimeout``).
    Callers should pass the resolved ``instances.mint_timeout_secs`` budget
    rather than leaving the 10s fail-fast default, or a restart on a
    slow-proxy host fails on the connect even after the user tuned the
    tunable for exactly this. Independent of *timeout_secs* (the overall
    wait_for budget): the outer wait_for is still the ultimate bound
    regardless of what ``ConnectTimeout`` allows internally.

    *stdout_tail* — on a non-zero exit, append a redacted tail of the remote's
    stdout to the message. For a subcommand such as ``update``, which prints
    its failure reasons to stdout; off by default, so ``restart`` keeps its
    stderr-only message.
    """
    remote_command = build_remote_command(
        remote_bin, subcommand, marker_port=_validate_port(marker_port)
    )
    argv, env = await asyncio.to_thread(
        ssh_spawn_argv_env,
        _build_ssh_argv(ssh_host, remote_command, connect_timeout_secs=connect_timeout_secs),
    )
    logger.info("Running 'kirocrew %s' on %s", subcommand, ssh_host)
    try:
        proc = await spawn_one_shot_ssh(argv, env)
    except OSError as e:
        return -1, f"failed to spawn ssh: {e}"
    try:
        out_b, err_b = await asyncio.wait_for(communicate_capped(proc), timeout=timeout_secs)
    except asyncio.TimeoutError:
        await kill_and_reap(proc)
        return -1, f"timed out after {timeout_secs}s"
    # Proxy-controlled stderr (e.g. a WSSH banner) can carry credential-looking
    # text or exfil URLs; redact before returning since callers surface this head.
    safe_err = await _redacted_stderr(err_b, keep_end=False, limit=300)
    rc = proc.returncode if proc.returncode is not None else -1
    if stdout_tail and rc != 0:
        safe_out = _redacted_output_tail(out_b.stdout_tail())
        return rc, _with_stdout_tail(safe_err, safe_out)
    return rc, safe_err
