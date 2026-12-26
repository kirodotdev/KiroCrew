"""Sandboxed child processes: the gateway's spawn chokepoint, with no widening knob.

:func:`sandboxed_argv` is ``kiro_crew.sandbox.sandboxed_spawn_argv`` limited to the
choices that keep or tighten the sandbox: the ``standard`` tier (credential homes
hidden, git-over-SSH and the AWS CLI usable), the ``strict`` one (those hidden
too), or :data:`INSTALL_SANDBOX_MODE` (seam level 69), the tier the install's own
config and governance give the agent, resolved by the gateway and never looser than
``standard``. The private chokepoint's other parameters lift a mask, open a write window
inside a sealed parent or reclassify the child, which is the gateway's decision
for its own spawns and never an app's, so they are not offered. The four mask options
offered only add: ``extra_hidden_dirs`` (seam level 18) hides more of the disk from the
child, ``hide_data_home_secrets`` (seam level 21) hides the data home's secrets,
``hide_data_home`` (seam level 71) hides the whole data home but the four governance
ceilings and a working directory inside the app's own ``data_dir``, and
``hide_kiro_home`` (seam level 94), beside it, hides kiro-cli's own folders the same way.
None lifts anything the tier hides.

:func:`run_sandboxed` and :func:`run_sandboxed_async` prepare, run and clean up in
one call, with the gateway's resource limits applied after ``exec``; prefer them.
A caller that needs the child's stdio as a stream prepares with
:func:`sandboxed_argv_async` instead and starts the plan with ``spawn_limited``
(seam level 75), which applies the same limits, or runs the returned argv with the
returned environment itself, without them; either way it removes the returned cleanup
path, when it is not ``None``, once the child has exited.

:func:`minimal_env` is the base environment the gateway gives its own install and
build children: this process's location hints and nothing else.
"""

from __future__ import annotations

import asyncio
import contextlib
import os
import stat
import subprocess
from collections.abc import Awaitable, Iterable, Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any, TypedDict

from kiro_crew import platform_compat, sandbox
from kiro_crew.apps.backend_sdk import _platform, limited_spawn
from kiro_crew.apps.registry_pipeline import subprocess_env

if TYPE_CHECKING:
    from kiro_crew.apps.backend_sdk.limited_spawn import SandboxedPlan
    from kiro_crew.apps.context import AppContext

#: Raised when the gateway could not, or will not, sandbox the child. No child was
#: started. The gateway's own class, so ``except SandboxUnavailableError`` catches
#: what it raises.
SandboxUnavailableError = sandbox.SandboxUnavailableError

#: The tiers an app may name. ``off`` and every other value but
#: :data:`INSTALL_SANDBOX_MODE` are refused.
SANDBOX_MODES = ("standard", "strict")

#: The ``mode`` that asks for the install's own tier rather than naming one (seam level
#: 69). The gateway resolves it on every spawn from what it reads itself: the operator's
#: ``agent.sandbox`` (:func:`configured_sandbox_mode`), clamped up to the governed floor
#: (:func:`effective_sandbox_mode`), then raised to ``standard`` when that is looser
#: (``off``), so a child never runs outside the sandbox. Nothing the app passes picks the
#: tier: ``cc`` reaches a child only this way, from the install. Where the child would
#: run in an enclosing sandbox looser than that tier (a spawned backend's own, which a
#: child cannot leave), the spawn raises :data:`SandboxUnavailableError` instead. Pass
#: this constant, not its value, so the adoption pin tool counts the level.
INSTALL_SANDBOX_MODE = "install"


def configured_sandbox_mode() -> str:
    """The operator's ``agent.sandbox`` tier, as written in the config (level 22).

    ``kiro_crew.sandbox.configured_sandbox_mode``, looked up at call time: the tier the
    operator chose for the agent's own sessions (``"auto"``, ``"standard"``, ``"cc"``,
    ``"strict"`` or ``"off"``), with the gateway's fallback when the config cannot be
    read, so an unreadable config never reads as a looser tier. A governed floor can
    still raise it: ask :func:`effective_sandbox_mode` for the tier that applies. It
    reads the config file, so call it off the event loop.
    """
    return str(sandbox.configured_sandbox_mode())


def effective_sandbox_mode(mode: str) -> str:
    """The tier the gateway would actually apply for *mode* on this host (level 22).

    ``kiro_crew.sandbox.effective_sandbox_mode``, looked up at call time: *mode*
    clamped up to the governed ``sandbox.min_level`` floor, when there is one. It is
    a read with no spawn and no side effect, for a caller whose own refusal depends on
    whether the agent is sandboxed, so that it trusts the tier that runs rather than
    the raw config value. It reads the governance policy, so call it off the event
    loop. When the policy of a host that must be governed cannot be composed it
    raises: refuse whatever depended on the answer. In a spawned backend the
    platform context is resolved first (``_platform.ensure_context``), as for the
    spawn names, since the governed floor is read from it.
    """
    _platform.ensure_context()
    return str(sandbox.effective_sandbox_mode(mode))


def _tier_scale() -> tuple[str, ...]:
    """The tiers in the gateway's own strictness order, loosest first, read at call time."""
    from kiro_crew.platform.governance import _ORDINAL_SCALES

    return tuple(_ORDINAL_SCALES["sandbox"])


def stricter_sandbox_mode(mode: str, floor: str) -> str:
    """The stricter of the tier *mode* and the tier *floor*, as a canonical name (level 48).

    ``kiro_crew.sandbox._clamp_sandbox_mode_to_floor``, looked up at call time, the clamp
    every spawn path applies to a governed ``sandbox.min_level``: *mode* raised to
    *floor* when it is looser, under the strictness order governance owns, so a tier
    added there is honoured with no copy of the order here. A *mode* the order does not
    know is clamped up to *floor*, never read as looser than it, and on a build that
    cannot run ``off`` the clamp reads ``off`` as the shipped tier. ``auto`` reads as
    ``standard`` in *floor* and in the answer. The answer is a tier of the order, the
    gateway's own: it can be one the spawn names here do not take by name (they take
    :data:`SANDBOX_MODES`, ``standard`` and ``strict``), such as ``cc``, so a caller that
    names the tier runs a child at ``strict`` for any answer stricter than ``standard``;
    a child runs at ``cc`` only through :data:`INSTALL_SANDBOX_MODE`, when that is the
    install's own tier. *floor* is a tier of the order or ``auto``; anything else raises
    :class:`ValueError`, and a non-``str`` argument :class:`TypeError`. It reads no
    config, policy or file, and starts nothing.
    """
    if not isinstance(mode, str) or not isinstance(floor, str):
        raise TypeError("stricter_sandbox_mode takes two tier names (str)")
    aliases = sandbox._SANDBOX_MODE_ALIASES
    floor = aliases.get(floor, floor)
    if floor not in _tier_scale():
        raise ValueError(f"unknown sandbox tier {floor!r}; expected one of {_tier_scale()}")
    clamped = str(sandbox._clamp_sandbox_mode_to_floor(mode, floor))
    return aliases.get(clamped, clamped)


#: Bytes one step of a capped drain reads from a pipe. It bounds one allocation, so a
#: child is stopped within one step of passing its cap.
_PIPE_CHUNK_BYTES = 64 * 1024

#: Seconds between two looks at a ``reap_group=True`` child's exit status.
_EXIT_POLL_SECS = 0.05


class OutputLimitExceeded(subprocess.SubprocessError):
    """A :func:`run_sandboxed_async` child wrote more than its ``max_output_bytes``.

    Raised once the child and its process group were killed and the child reaped.
    ``limit`` is the cap, and ``stdout`` and ``stderr`` are what was kept, at most
    ``limit`` bytes of each. ``cmd`` is the argv as the caller passed it; the
    message does not quote it.
    """

    def __init__(self, cmd: list[str], limit: int, stdout: bytes, stderr: bytes) -> None:
        super().__init__(f"the child wrote more than {limit} bytes to a pipe and was stopped")
        self.cmd = cmd
        self.limit = limit
        self.stdout = stdout
        self.stderr = stderr


class _PipeOverflow(Exception):
    """Internal: a pipe passed the cap *limit*. Carries what each pipe kept."""

    def __init__(self, limit: int, stdout: bytes, stderr: bytes) -> None:
        super().__init__()
        self.limit = limit
        self.stdout = stdout
        self.stderr = stderr


SpawnPlan = tuple[list[str], dict[str, str], str | None]

#: The ``subprocess.run`` keywords :func:`run_sandboxed` forwards. Each one shapes
#: the child's stdio, its working directory or how its result is reported. Every
#: other keyword is refused, because ``run_limited`` and ``subprocess.run`` also take
#: ones that add reach: ``profile`` picks the resource limits (``"none"`` lifts them),
#: ``executable`` replaces the program the sandbox wrapper starts, and ``pass_fds`` /
#: ``close_fds`` hand the child this process's descriptors beyond its stdio.
RUN_KWARGS = frozenset(
    {
        "input",
        "capture_output",
        "timeout",
        "check",
        "cwd",
        "stdin",
        "stdout",
        "stderr",
        "text",
        "encoding",
        "errors",
        "universal_newlines",
        "bufsize",
    }
)


def _checked_mode(mode: str) -> str:
    """The accepted literal *mode* names, compared by ``str.__eq__``, or ``ValueError``.

    The literal is what goes on, never *mode* itself, so a ``str`` subclass whose own
    ``__eq__`` and ``__ne__`` disagree cannot pass the check as one value and reach the
    chokepoint as another.
    """
    if isinstance(mode, str):
        for accepted in (*SANDBOX_MODES, INSTALL_SANDBOX_MODE):
            if str.__eq__(mode, accepted):
                return accepted
    raise ValueError(
        f"sandbox mode must be one of {(*SANDBOX_MODES, INSTALL_SANDBOX_MODE)}, not {mode!r}"
    )


def _enclosing_holds(enclosing: str, tier: str) -> bool:
    """Whether a child started in a Kiro Crew sandbox at *enclosing* runs at *tier* or stricter.

    Such a child cannot leave that sandbox and is not wrapped again, so it runs at
    *enclosing* (``sandbox.enclosing_sandbox_tier``'s answer). Any Kiro Crew sandbox holds
    ``standard``; a stricter *tier* is held only by a tier the strictness order puts at or
    above it, so ``"unknown"`` holds no tier above ``standard``. The install tier and
    ``run_git_isolated`` refuse a spawn on ``False``.
    """
    if tier == "standard":
        return True
    return enclosing != "unknown" and stricter_sandbox_mode(enclosing, tier) == enclosing


def _looser_enclosing_refusal(
    enclosing: str, wanted: str, detail: str
) -> sandbox.SandboxUnavailableError:
    """The refusal of a child that would run in the enclosing sandbox at *enclosing*, not *wanted*."""
    held = "a tier that is not known" if enclosing == "unknown" else f"the {enclosing} tier"
    return SandboxUnavailableError(
        f"this process runs inside a sandbox at {held}, and a child started here runs in "
        f"it rather than at {wanted}, so no child was started",
        kind="no_backend",
        detail=detail,
    )


def _install_tier() -> str:
    """The tier a spawn that asked for :data:`INSTALL_SANDBOX_MODE` runs at.

    The operator's ``agent.sandbox`` (``sandbox.configured_sandbox_mode``, with its
    fallback for an unreadable config), clamped up to the governed ``sandbox.min_level``
    floor (``sandbox.effective_sandbox_mode``, which raises where the policy of a host
    that must be governed cannot be composed), then raised to ``standard`` by
    :func:`stricter_sandbox_mode`, all looked up at call time. ``off``, and a value the
    order does not know, therefore resolve to ``standard``, and the answer is the
    gateway's canonical tier name (``auto`` reads as ``standard``). It reads the config
    and the policy, so it blocks; the platform context is resolved first by the caller.

    A process already inside a Kiro Crew sandbox (a spawned backend runs in one) cannot
    sandbox its child again: the chokepoint passes the child through into the enclosing
    sandbox, at that sandbox's tier, as it does for a named tier. When that tier is
    looser than the install's, or is not known and the install's is above ``standard``,
    the child would run looser than the install, so this raises
    :data:`SandboxUnavailableError` and nothing is prepared.
    """
    configured = sandbox.configured_sandbox_mode()
    tier = stricter_sandbox_mode(str(sandbox.effective_sandbox_mode(configured)), "standard")
    enclosing = sandbox.enclosing_sandbox_tier()
    if enclosing is None or _enclosing_holds(enclosing, tier):
        return tier
    raise _looser_enclosing_refusal(
        enclosing,
        f"the install's {tier} tier",
        f"enclosing sandbox tier {enclosing}, install tier {tier}",
    )


def _resolved_mode(checked: str) -> str:
    """*checked* as the tier the chokepoint is given, the install's own for the install mode."""
    return _install_tier() if checked == INSTALL_SANDBOX_MODE else checked


async def _resolved_mode_off_loop(checked: str) -> str:
    """:func:`_resolved_mode` with the config and policy read on a worker thread."""
    if checked != INSTALL_SANDBOX_MODE:
        return checked
    return await asyncio.to_thread(_install_tier)


def _checked_run_kwargs(run_kwargs: dict[str, Any]) -> dict[str, Any]:
    refused = sorted(set(run_kwargs) - RUN_KWARGS)
    if refused:
        raise TypeError(
            f"run_sandboxed does not accept {', '.join(refused)}; "
            f"it forwards only {', '.join(sorted(RUN_KWARGS))}"
        )
    return run_kwargs


def _checked_output_cap(cap: int | None) -> int | None:
    # None keeps the uncapped read; any other value must be a positive int, so the cap
    # can only lower what the caller receives.
    if cap is None:
        return None
    if isinstance(cap, bool) or not isinstance(cap, int) or cap < 1:
        raise ValueError(f"max_output_bytes must be a positive int or None, not {cap!r}")
    return cap


def _checked_reap_group(reap_group: object) -> bool:
    # Only a real bool turns the kill on. The child gets a process group of its own on
    # POSIX alone, so Windows refuses the keyword rather than doing nothing.
    if type(reap_group) is not bool:
        raise TypeError(f"reap_group must be a bool, not {type(reap_group).__name__}")
    if reap_group and not platform_compat.IS_POSIX:
        raise ValueError("reap_group=True needs POSIX process groups; it is refused on Windows")
    return reap_group


def _ceiling_targets() -> tuple[str, ...]:
    """The data home's read-only leaves, as absolute paths, in each spelling the sandbox seals.

    ``sandbox._CREW_READONLY_TARGETS`` under the home directory (both data-home
    spellings) and ``sandbox._relocated_crew_targets`` for a data home moved out from
    under it: the governance ceilings (``security_policy.json``, ``profiles``,
    ``admission_policy.json``, ``computer_use.json``) and the gateway-managed records
    in-sandbox code reads.
    """
    home = str(Path.home())
    return (
        *(os.path.join(home, rel) for rel in sandbox._CREW_READONLY_TARGETS),
        *sandbox._relocated_crew_targets(tuple(sandbox._CREW_READONLY_LEAVES)),
    )


def _spellings(path: str) -> set[str]:
    return {os.path.normcase(os.path.normpath(path)), os.path.normcase(os.path.realpath(path))}


def _within(child: str, parent: str) -> bool:
    return child == parent or child.startswith(parent.rstrip(os.sep) + os.sep)


#: ``(read-only leaf, one spelling of it)`` pairs, computed once per check.
_CeilingSpellings = tuple[tuple[str, str], ...]


def _ceiling_spellings() -> _CeilingSpellings:
    return tuple(
        (target, spelling) for target in _ceiling_targets() for spelling in _spellings(target)
    )


def _ceiling_overlap(path: str, ceilings: _CeilingSpellings | None = None) -> str | None:
    """The read-only leaf *path* is, holds or sits in, or ``None`` when it touches none."""
    mine = _spellings(path)
    for target, theirs in _ceiling_spellings() if ceilings is None else ceilings:
        if any(_within(m, theirs) or _within(theirs, m) for m in mine):
            return target
    return None


#: The data-home leaves a ``hide_data_home_secrets`` child may still read: the four
#: governance ceilings, which in-sandbox code resolves and which read as the permissive
#: default when hidden. Each is one of the sandbox's read-only leaves
#: (``sandbox._CREW_READONLY_LEAVES``), so it stays readable and is never writable.
#: Every other read-only leaf, the ones holding a token or a key among them, is hidden.
READABLE_CEILING_LEAVES: tuple[str, ...] = (
    "security_policy.json",
    "profiles",
    "admission_policy.json",
    "computer_use.json",
)


def _crew_leaf_targets(leaves: tuple[str, ...]) -> tuple[str, ...]:
    """*leaves* as absolute paths under both data-home spellings and a relocated home."""
    home = str(Path.home())
    return (
        *(os.path.join(home, rel) for rel in sandbox._crew_home_entries(leaves)),
        *sandbox._relocated_crew_targets(leaves),
    )


def _data_home_secret_dirs() -> tuple[str, ...]:
    """The gateway's own secret paths and the data home's read-only leaves, but four ceilings.

    ``security.sensitive_home_dirs()``, looked up at call time and joined to the home
    directory as the sandbox joins its own lists, and its data-home leaves re-anchored
    under a data home moved out from under it (``sandbox._relocated_crew_targets``), so
    the secrets at the live data home are covered as well: the credential homes,
    ``.env``, ``live_target.json``, ``.local_secret``, ``sel_hmac.key`` and the rest of
    that list. Then every read-only leaf of the sandbox (``sandbox._CREW_READONLY_LEAVES``)
    at the same spellings, so the per-bridge tokens of ``crew-oauth-bridge``, the signed
    ``session-tokens`` and the other read-only records are hidden too. Only the
    :data:`READABLE_CEILING_LEAVES` stay readable to the child, and are never writable:
    an entry that is, holds or sits in one of them is left out. A path the gateway adds
    to either list reaches the app with the wheel.
    """
    # Imported here: the security stack is loaded only by a spawn that asks for this.
    from kiro_crew import security

    home = str(Path.home())
    rels = [rel.replace(os.sep, "/") for rel in security.sensitive_home_dirs()]
    prefixes = tuple(f"{prefix.rstrip('/')}/" for prefix in security.crew_home_prefixes())
    leaves = dict.fromkeys(
        rel[len(prefix) :] for rel in rels for prefix in prefixes if rel.startswith(prefix)
    )
    hidden_readonly = tuple(
        leaf for leaf in sandbox._CREW_READONLY_LEAVES if leaf not in READABLE_CEILING_LEAVES
    )
    candidates = (
        *(os.path.join(home, rel) for rel in rels),
        *sandbox._relocated_crew_targets(tuple(leaves)),
        *_crew_leaf_targets(hidden_readonly),
    )
    readable = tuple(
        (target, spelling)
        for target in _crew_leaf_targets(READABLE_CEILING_LEAVES)
        for spelling in _spellings(target)
    )
    kept = (
        os.path.abspath(path) for path in candidates if _ceiling_overlap(path, readable) is None
    )
    return tuple(dict.fromkeys(kept))


def _normalized_hidden_dirs(dirs: Iterable[str | os.PathLike[str]] | None) -> tuple[str, ...]:
    """*dirs* as absolute paths, each made absolute once here, or a ``TypeError``/``ValueError``.

    A relative entry is resolved against this process's working directory, the one
    place it is resolved, so the overlap check and the chokepoint read the same path.
    """
    if dirs is None:
        return ()
    if isinstance(dirs, (str, bytes, os.PathLike)):
        raise TypeError("extra_hidden_dirs takes a list of paths, not one path")
    hidden: list[str] = []
    for entry in dirs:
        if not isinstance(entry, (str, os.PathLike)):
            raise TypeError(
                f"an extra_hidden_dirs entry must be a str or os.PathLike, not {type(entry).__name__}"
            )
        path = os.fspath(entry)
        if not isinstance(path, str) or not path or "\x00" in path:
            raise ValueError("an extra_hidden_dirs entry must be a non-empty str path")
        hidden.append(os.path.abspath(path))
    return tuple(dict.fromkeys(hidden))


def _checked_secrets_flag(value: bool) -> bool:
    if not isinstance(value, bool):
        raise TypeError(f"hide_data_home_secrets must be a bool, not {type(value).__name__}")
    return value


def _checked_keep_flag(value: bool) -> bool:
    if not isinstance(value, bool):
        raise TypeError(f"keep_session_services must be a bool, not {type(value).__name__}")
    return value


def _caller_hidden(hidden: tuple[str, ...], data_home_secrets: bool) -> tuple[str, ...]:
    """*hidden*, plus the data home's secrets when asked, or a ``ValueError``.

    An entry of *hidden* that is, holds or sits in one of the data home's read-only
    leaves raises ``ValueError``: hiding a ceiling from the process that enforces it
    reads as the permissive default, so that mask would remove the ceiling rather than
    protect it. *data_home_secrets* adds :func:`_data_home_secret_dirs`, which hides
    the read-only leaves too and leaves out only the four governance ceilings. It
    resolves paths, so it blocks.
    """
    ceilings = _ceiling_spellings()
    for path in hidden:
        ceiling = _ceiling_overlap(path, ceilings)
        if ceiling is not None:
            raise ValueError(
                f"extra_hidden_dirs may not hide {path}: it overlaps {ceiling}, "
                "which the sandbox keeps readable and never writable"
            )
    if data_home_secrets:
        hidden = tuple(dict.fromkeys((*hidden, *_data_home_secret_dirs())))
    return hidden


def _require_mask_applies(hidden: tuple[str, ...], mode: str) -> None:
    """Refuse a spawn whose masks would not reach the child.

    ``sandbox.credential_mask_applies`` names the outcomes that hand back a child the
    masks never reach (no backend, a spawn already inside a Kiro Crew sandbox); those
    raise :data:`SandboxUnavailableError`, so the child is not started with the paths
    readable. It can probe the backend, so it blocks.
    """
    if hidden and not sandbox.credential_mask_applies(mode):
        raise SandboxUnavailableError(
            "the hidden paths cannot be applied to a child on this host, so no child was "
            "started",
            kind="no_backend",
            detail="the sandbox would not carry the hidden paths for this spawn",
        )


class SpawnOptions(TypedDict, total=False):
    """The mask keywords one spawn hands the gateway's chokepoint."""

    extra_hidden_dirs: tuple[str, ...]
    extra_hidden_dir_ids: tuple[tuple[str, int, int], ...]
    extra_private_dirs: tuple[str, ...]
    extra_private_dir_ids: tuple[tuple[str, int, int], ...]
    extra_readonly_windows: tuple[str, ...]
    extra_expose_files: tuple[str, ...]


@dataclass(frozen=True)
class SpawnMasks:
    """What one spawn hides and re-opens, checked and resolved once before it is prepared.

    ``hidden`` is every mask. The other fields are set only by ``hide_data_home``
    (:mod:`~kiro_crew.apps.backend_sdk.data_home_mask`): the working directory's
    window and its identity, the ceilings' read-only window and files, and ``cwd``,
    the resolved directory the child starts in, which the window opens. ``hidden_ids`` are
    the identities of the data home's masks that go by a name with a link in it.
    """

    hidden: tuple[str, ...] = ()
    hidden_ids: tuple[tuple[str, int, int], ...] = ()
    private_dirs: tuple[str, ...] = ()
    private_dir_ids: tuple[tuple[str, int, int], ...] = ()
    readonly_windows: tuple[str, ...] = ()
    expose_files: tuple[str, ...] = ()
    cwd: str | None = None
    cwd_id: tuple[str, int, int] | None = None

    def options(self) -> SpawnOptions:
        """The chokepoint keywords, each only when it carries something."""
        options: SpawnOptions = {}
        if self.hidden:
            options["extra_hidden_dirs"] = self.hidden
        if self.hidden_ids:
            options["extra_hidden_dir_ids"] = self.hidden_ids
        if self.private_dirs:
            options["extra_private_dirs"] = self.private_dirs
        if self.private_dir_ids:
            options["extra_private_dir_ids"] = self.private_dir_ids
        if self.readonly_windows:
            options["extra_readonly_windows"] = self.readonly_windows
        if self.expose_files:
            options["extra_expose_files"] = self.expose_files
        return options

    def confirm_cwd(self) -> None:
        """Refuse when the window's path names a directory other than the one checked.

        Run after the spawn is prepared and before the child starts, so a directory
        swapped, moved or removed in between stops the start with ``ValueError``. The
        Linux launcher checks the same identity again before it binds the window. It
        reads the filesystem, so it blocks.
        """
        if self.cwd_id is None:
            return
        path, dev, ino = self.cwd_id
        try:
            moved = os.path.realpath(path) != path
            info = os.lstat(path)
        except (OSError, ValueError):
            moved, info = True, None
        if moved or info is None or not stat.S_ISDIR(info.st_mode):
            raise ValueError("the child's working directory moved after it was checked")
        if (info.st_dev, info.st_ino) != (dev, ino):
            raise ValueError("the child's working directory was replaced after it was checked")

    async def confirm_cwd_off_loop(self) -> None:
        """:meth:`confirm_cwd` on a worker thread, when there is a window to confirm."""
        if self.cwd_id is not None:
            await asyncio.to_thread(self.confirm_cwd)


@contextlib.contextmanager
def _prepare_refusals(masks: SpawnMasks) -> Iterator[None]:
    """A pinned window the chokepoint will not open refuses as :data:`SandboxUnavailableError`.

    The macOS profile writer re-reads each pinned window just before it writes the
    profile and raises ``SandboxCeilingUnsealable`` when the name reaches another one;
    a ``hide_data_home`` spawn reports that, as every other refusal of its mask, with the
    SDK's own class. Nothing was started.
    """
    try:
        yield
    except sandbox.SandboxCeilingUnsealable as exc:
        if not masks.private_dir_ids:
            raise
        raise SandboxUnavailableError(
            "the sandbox would not open the working directory or a ceiling for this "
            "child, so no child was started",
            kind="no_backend",
            detail=str(exc),
        ) from exc


def _checked_kiro_home(value: object, data_home: bool | AppContext) -> bool:
    """``hide_kiro_home`` as given: a bool, and ``True`` only beside ``hide_data_home``."""
    if type(value) is not bool:
        raise TypeError(f"hide_kiro_home must be a bool, not {type(value).__name__}")
    if value and data_home is False:
        # kiro-cli's folders are roots of the whole-data-home mask, which needs that mask.
        raise ValueError("hide_kiro_home=True needs hide_data_home")
    return value


def _checked_data_home(value: object) -> bool | AppContext:
    """``hide_data_home`` as given: a bool, or the calling app's own context."""
    if isinstance(value, bool):
        return value
    # Imported here: only an in-process app holds a context, and it has loaded this.
    from kiro_crew.apps.context import AppContext

    if isinstance(value, AppContext):
        return value
    raise TypeError(
        f"hide_data_home takes a bool or the app's context (ctx), not {type(value).__name__}"
    )


def _caller_of(
    data_home: bool | AppContext, app_name: str | None
) -> tuple[str, Path | None] | None:
    """``(app name, the context's data_dir)`` the exemption is judged for, or ``None``.

    A context names its app. ``True`` names *app_name*, which a sandboxed child's start
    passes, or else the ``KIROCREW_APP_NAME`` the gateway set in a spawned backend; with
    neither, no app is named and no working directory in the data home is exempt.
    """
    if isinstance(data_home, bool):
        from kiro_crew.apps.backend_sdk.audit import spawned_app_name

        name = app_name if app_name is not None else spawned_app_name()
        return (name, None) if name else None
    if app_name is not None and data_home.name != app_name:
        raise ValueError("hide_data_home was given another app's context")
    return data_home.name, data_home.data_dir


def _resolved_masks(
    hidden: tuple[str, ...],
    mode: str,
    data_home_secrets: bool,
    data_home: bool | AppContext,
    cwd: Any,
    app_name: str | None,
    hide_kiro_home: bool = False,
) -> SpawnMasks:
    """The checked masks for one spawn, or the refusal. It resolves paths, so it blocks.

    The caller's paths are checked against the ceilings before any root of the data home,
    kiro-cli's folders included, is added, so those roots never meet that check.
    """
    hidden = _caller_hidden(hidden, data_home_secrets or data_home is not False)
    if data_home is False:
        masks = SpawnMasks(hidden=hidden)
    else:
        # Imported here: the whole-data-home mask is loaded only by a spawn that asks.
        from kiro_crew.apps.backend_sdk import data_home_mask

        masks = data_home_mask.whole_data_home(
            hidden, cwd, _caller_of(data_home, app_name), hide_kiro_home=hide_kiro_home
        )
    _require_mask_applies(masks.hidden, mode)
    return masks


def _masks_for(
    dirs: Iterable[str | os.PathLike[str]] | None,
    mode: str,
    data_home_secrets: bool,
    data_home: object = False,
    cwd: Any = None,
    app_name: str | None = None,
    hide_kiro_home: object = False,
) -> SpawnMasks:
    hidden = _normalized_hidden_dirs(dirs)
    secrets = _checked_secrets_flag(data_home_secrets)
    whole = _checked_data_home(data_home)
    kiro = _checked_kiro_home(hide_kiro_home, whole)
    if not (hidden or secrets or whole is not False):
        return SpawnMasks()
    return _resolved_masks(hidden, mode, secrets, whole, cwd, app_name, kiro)


async def _masks_off_loop(
    dirs: Iterable[str | os.PathLike[str]] | None,
    mode: str,
    data_home_secrets: bool,
    data_home: object = False,
    cwd: Any = None,
    app_name: str | None = None,
    hide_kiro_home: object = False,
) -> SpawnMasks:
    hidden = _normalized_hidden_dirs(dirs)
    secrets = _checked_secrets_flag(data_home_secrets)
    whole = _checked_data_home(data_home)
    kiro = _checked_kiro_home(hide_kiro_home, whole)
    if not (hidden or secrets or whole is not False):
        return SpawnMasks()
    return await asyncio.to_thread(
        _resolved_masks, hidden, mode, secrets, whole, cwd, app_name, kiro
    )


def minimal_env(**extra: str) -> dict[str, str]:
    """This process's environment cut to location hints, plus *extra* (seam level 17).

    The ``kiro_crew.apps.registry`` facade's ``minimal_env``, looked up at call time on
    its owner ``registry_pipeline.subprocess_env``, which a write through the facade
    also reaches; importing the facade would load the whole App Registry into a
    spawned backend. It is the allowlist the gateway gives its own install and build
    children (``PATH``, ``HOME``, the locale, the temp and per-user directories, the
    SSH agent socket and a few tool homes, with their Windows spellings), so API keys,
    tokens and cloud credentials in this process's environment are not passed on. It
    only removes variables this process already has; *extra* is added as given. Pass
    it as ``env`` to :func:`run_sandboxed`, which scrubs it again.
    """
    return subprocess_env.minimal_env(**extra)


def sandboxed_argv(
    argv: list[str],
    *,
    mode: str = "standard",
    env: dict[str, str] | None = None,
    strip_python_env: bool = False,
    extra_hidden_dirs: Iterable[str | os.PathLike[str]] = (),
    hide_data_home_secrets: bool = False,
    hide_data_home: bool | AppContext = False,
    keep_session_services: bool = False,
    hide_kiro_home: bool = False,
) -> SpawnPlan:
    """``(wrapped argv, scrubbed environment, cleanup path)`` for running *argv*.

    *env* is the base environment to scrub (this process's own when ``None``);
    ``strip_python_env`` drops ``PYTHONPATH`` and ``PYTHONHOME`` so a foreign Python
    child does not inherit the gateway's interpreter paths. Raises
    :data:`SandboxUnavailableError` when the host refuses the spawn and
    ``ValueError`` for a *mode* outside :data:`SANDBOX_MODES` that is not
    :data:`INSTALL_SANDBOX_MODE`.

    ``mode=INSTALL_SANDBOX_MODE`` (seam level 69) runs the child at the install's own
    tier, which the gateway resolves on this call from its config and governance
    (``standard``, ``cc`` or ``strict``; ``off`` resolves to ``standard``), never from
    an argument. The hidden paths below are checked against that tier, and the spawn
    goes through the same chokepoint with the same environment scrub as a named tier.
    Where the policy of a host that must be governed cannot be composed it raises,
    and nothing is prepared. In a process already inside a Kiro Crew sandbox looser
    than that tier (a spawned backend runs in one, at ``standard`` unless a governed
    floor raises it), where the child would run in that sandbox, it raises
    :data:`SandboxUnavailableError`.

    *extra_hidden_dirs* (seam level 18) are more paths to hide from the child, on top
    of everything the tier hides; nothing the tier hides can be lifted by them. Each
    is made absolute once, against this process's working directory. An entry that
    overlaps one of the data home's read-only leaves (the governance ceilings among
    them) raises ``ValueError``, and a spawn that would not carry the paths raises
    :data:`SandboxUnavailableError`; nothing is prepared on either.

    ``hide_data_home_secrets=True`` (seam level 21) also hides every path of the
    gateway's own read+write-blocked list (``security.sensitive_home_dirs()``: the
    credential homes and the data home's secrets, such as ``.env``,
    ``live_target.json``, ``.local_secret`` and ``sel_hmac.key``) and every read-only
    leaf of the data home (the per-bridge tokens of ``crew-oauth-bridge`` and the
    signed ``session-tokens`` among them), at the data home's default and live
    locations. Only the four governance ceilings (:data:`READABLE_CEILING_LEAVES`:
    ``security_policy.json``, ``profiles``, ``admission_policy.json``,
    ``computer_use.json``) stay readable to the child, and never writable. It only adds
    masks, and is refused as *extra_hidden_dirs* is when the spawn would not carry
    them. Pass a bool.

    *hide_data_home* (seam level 71) hides the whole data home, every root it is
    reached at, and everything ``hide_data_home_secrets=True`` hides, which it implies.
    Only the four governance ceilings stay readable, and never writable. The other
    spawn names also keep the child's working directory open, read and write, when it
    sits strictly inside the calling app's own ``data_dir``; this name takes no working
    directory, so here nothing else is open. Pass ``True`` or the app's context
    (``ctx``); see :mod:`~kiro_crew.apps.backend_sdk.data_home_mask` for the rules and
    refusals.

    ``keep_session_services=True`` (seam level 93) is for a call that starts, stops or
    reads pods as user units (``kirocrew pod up|down|restart|status|ls``): the child's
    plan leaves the user service manager and the session buses reachable, which every
    other sandboxed child loses. It adds no reach to a caller already inside a sandbox
    (a spawned backend, an MCP server), whose child passes through the sandbox it is
    in. Pass a bool.

    ``hide_kiro_home=True`` (seam level 94), beside *hide_data_home*, hides kiro-cli's own
    folders too, ``~/.kiro`` and the folder ``KIRO_HOME`` names, each when it is a
    directory, with the same four ceilings readable at every data home inside them and
    nothing else open; a program installed in one of them cannot be run by the child. On
    the names that take a working directory, one inside those folders must sit strictly
    inside the app's own ``data_dir``, as one in the data home must. A folder that is or
    holds the home directory raises :data:`SandboxUnavailableError`. A value that is not
    a bool raises ``TypeError``, and ``True`` without *hide_data_home* raises
    ``ValueError``; nothing is prepared on any of them.
    """
    checked = _checked_mode(mode)
    _checked_keep_flag(keep_session_services)
    _platform.ensure_context()
    tier = _resolved_mode(checked)
    masks = _masks_for(
        extra_hidden_dirs,
        tier,
        hide_data_home_secrets,
        hide_data_home,
        hide_kiro_home=hide_kiro_home,
    )
    with _prepare_refusals(masks):
        if keep_session_services:
            return sandbox.sandboxed_spawn_argv(
                argv,
                tier,
                env=env,
                strip_python_env=strip_python_env,
                keep_session_services=True,
                **masks.options(),
            )
        return sandbox.sandboxed_spawn_argv(
            argv, tier, env=env, strip_python_env=strip_python_env, **masks.options()
        )


async def sandboxed_argv_async(
    argv: list[str],
    *,
    mode: str = "standard",
    env: dict[str, str] | None = None,
    strip_python_env: bool = False,
    extra_hidden_dirs: Iterable[str | os.PathLike[str]] = (),
    hide_data_home_secrets: bool = False,
    hide_data_home: bool | AppContext = False,
    keep_session_services: bool = False,
    hide_kiro_home: bool = False,
) -> SandboxedPlan:
    """:func:`sandboxed_argv` prepared off the event loop.

    ``kiro_crew.sandbox.sandboxed_spawn_argv_async``: the preparation does
    filesystem work, so it runs on a worker thread and is shielded from
    cancellation, which would otherwise leave its cleanup path behind.
    *extra_hidden_dirs*, *hide_data_home_secrets* and *hide_data_home* are checked and
    resolved as :func:`sandboxed_argv` does it, off the loop, and so is
    *keep_session_services*.
    *hide_kiro_home* is checked and resolved the same way.

    The ``(argv, env, cleanup)`` tuple comes back as a ``SandboxedPlan`` (seam level 75),
    the one value :func:`~kiro_crew.apps.backend_sdk.limited_spawn.spawn_limited`
    starts, once and unchanged, under a resource-limit profile.
    """
    checked = _checked_mode(mode)
    _checked_keep_flag(keep_session_services)
    await _platform.ensure_context_off_loop()
    tier = await _resolved_mode_off_loop(checked)
    masks = await _masks_off_loop(
        extra_hidden_dirs,
        tier,
        hide_data_home_secrets,
        hide_data_home,
        hide_kiro_home=hide_kiro_home,
    )
    with _prepare_refusals(masks):
        if keep_session_services:
            wrapped, scrubbed, cleanup = await sandbox.sandboxed_spawn_argv_async(
                argv,
                tier,
                env=env,
                strip_python_env=strip_python_env,
                keep_session_services=True,
                **masks.options(),
            )
        else:
            wrapped, scrubbed, cleanup = await sandbox.sandboxed_spawn_argv_async(
                argv, tier, env=env, strip_python_env=strip_python_env, **masks.options()
            )
    return limited_spawn.issue_sandboxed_plan(wrapped, scrubbed, cleanup)


def _remove_cleanup(cleanup: str | None) -> None:
    if cleanup is not None:
        with contextlib.suppress(FileNotFoundError):
            os.unlink(cleanup)


async def _kill_tree(proc: "asyncio.subprocess.Process", group: int | None) -> None:
    """Kill *proc*'s process group *group* (when it has one), then the child itself.

    *group* was read while the child was alive, so it cannot name another group
    while any member of this one lives. Signalling it reaches a descendant that
    outlived the child (``sh -c "work &"``), which ``kill_and_reap`` does not
    group-kill once the child has been reaped.
    """
    if group is not None:
        with contextlib.suppress(Exception):
            platform_compat.kill_process_group(group, platform_compat.SIGKILL)
    await platform_compat.kill_and_reap(proc)


async def _stop_capped(proc: "asyncio.subprocess.Process", group: int | None) -> None:
    """:func:`_kill_tree` for a capped run: the same kills, then a reap that keeps nothing.

    ``kill_and_reap`` reaps through ``communicate()``, which keeps everything still
    written to the pipes, and a descendant that ``setsid()``-ed out of the group survives
    the kill holding them. So the capped run's cleanup sends the same signals (the
    group, the tree, the child), then drains both pipes in bounded reads that are
    discarded and waits for the child (``platform_compat._discard_output_until_exit``),
    under the same reap deadline, in the same shielded task. Past the deadline nothing
    reads the pipes, so a writer still alive there is held back by the pipe's flow
    control, not by this process's memory.
    """

    async def _cleanup() -> None:
        if group is not None:
            with contextlib.suppress(Exception):
                platform_compat.kill_process_group(group, platform_compat.SIGKILL)
        if proc.returncode is None and not platform_compat._shares_own_process_group(proc.pid):
            with contextlib.suppress(Exception):
                await platform_compat.kill_process_tree_async(proc.pid, platform_compat.SIGKILL)
        with contextlib.suppress(Exception):
            proc.kill()
        with contextlib.suppress(Exception, asyncio.TimeoutError):
            await asyncio.wait_for(
                platform_compat._discard_output_until_exit(proc),
                timeout=platform_compat.REAP_TIMEOUT_SECS,
            )

    await platform_compat._run_cleanup_shielded(_cleanup())


def _kill_exited_group(proc: "asyncio.subprocess.Process", group: int | None) -> None:
    """Kill the process group *proc* leads, once *proc* has exited (``reap_group=True``).

    The same kill :func:`_kill_tree` sends. *group* was read while the child was alive, and
    a group's id is not handed to another process while any member of the group lives.
    When it could not be read then, the child's own pid is that id (it started a session
    of its own), signalled only while a member still holds it. A group with no member
    left is not signalled.
    """
    if group is None:
        if not platform_compat.pgroup_exists(proc.pid):
            return
        group = proc.pid
    with contextlib.suppress(Exception):
        platform_compat.kill_process_group(group, platform_compat.SIGKILL)


async def _exited(proc: "asyncio.subprocess.Process") -> None:
    """Return once *proc* has exited, whether or not its pipes are still open.

    ``proc.wait()`` cannot serve: asyncio wakes its waiters only after every pipe has
    closed, and a member left holding stdout keeps one open. ``proc.returncode`` is set
    the moment the loop reaps the child, so it is polled instead, as the ACP runtime's
    exit watcher does.
    """
    while proc.returncode is None:
        await asyncio.sleep(_EXIT_POLL_SECS)


async def _read_then_reap_group(
    proc: "asyncio.subprocess.Process",
    read: Awaitable[tuple[bytes, bytes]],
    group: int | None,
) -> tuple[bytes, bytes]:
    """*read*, with the child's process group killed as soon as the child exits.

    The read drains both pipes from the start, so a child that writes more than a pipe
    holds before it exits is never held back. The group is killed at the child's exit,
    not at the end of its pipes: a member left holding a pipe ends with the group,
    instead of keeping the read open until the timeout. A read that fails first (past the
    output cap) raises before any kill, and the caller's stop handles it as before.
    """
    reader = asyncio.ensure_future(read)
    exited = asyncio.ensure_future(_exited(proc))
    try:
        await asyncio.wait((reader, exited), return_when=asyncio.FIRST_COMPLETED)
        if not reader.done():
            # The child exited with its pipes still open: end the group, which closes
            # them unless a member left it with setsid().
            _kill_exited_group(proc, group)
            return await reader
        output = reader.result()
        # The read ended, so the child has exited: end what it left running.
        _kill_exited_group(proc, group)
        return output
    finally:
        for task in (reader, exited):
            if not task.done():
                task.cancel()


def run_sandboxed(
    argv: list[str],
    *,
    mode: str = "standard",
    env: dict[str, str] | None = None,
    strip_python_env: bool = False,
    extra_hidden_dirs: Iterable[str | os.PathLike[str]] = (),
    hide_data_home_secrets: bool = False,
    hide_data_home: bool | AppContext = False,
    hide_kiro_home: bool = False,
    **run_kwargs: Any,
) -> "subprocess.CompletedProcess[Any]":
    """Run *argv* to completion inside the sandbox, under the gateway's resource limits.

    :func:`sandboxed_argv`, then ``kiro_crew.sandbox.run_limited`` with the scrubbed
    environment, then the cleanup path removed whatever the outcome. *run_kwargs*
    are the ``subprocess.run`` keywords in :data:`RUN_KWARGS` (``capture_output``,
    ``timeout``, ``cwd``, ``input``, ...); the child always gets the scrubbed
    environment. Any other keyword raises ``TypeError`` before anything is prepared.
    Past ``timeout`` the child is killed (its whole tree on Windows); a POSIX
    descendant that outlives it is not, so use :func:`run_sandboxed_async` for a
    child that leaves work running in the background. *extra_hidden_dirs* (seam level
    18) and *hide_data_home_secrets* (seam level 21) are checked and resolved as
    :func:`sandboxed_argv` does it, before anything is prepared.

    *hide_data_home* (seam level 71) hides the whole data home as
    :func:`sandboxed_argv` does it, and keeps ``cwd`` open, read and write, when it sits
    strictly inside the calling app's own ``data_dir``. The ``cwd`` is resolved once,
    the child starts in that resolved directory, and a directory that changed between
    the check and the start refuses the run. A ``cwd`` anywhere else in the data home
    refuses it before anything is prepared. *hide_kiro_home* (seam level 94) is checked
    and resolved as :func:`sandboxed_argv` does it, ``cwd`` judged in kiro-cli's folders
    as in the data home.
    """
    forwarded = _checked_run_kwargs(run_kwargs)
    checked = _checked_mode(mode)
    _platform.ensure_context()
    tier = _resolved_mode(checked)
    masks = _masks_for(
        extra_hidden_dirs,
        tier,
        hide_data_home_secrets,
        hide_data_home,
        forwarded.get("cwd"),
        hide_kiro_home=hide_kiro_home,
    )
    if masks.cwd is not None:
        forwarded = {**forwarded, "cwd": masks.cwd}
    with _prepare_refusals(masks):
        wrapped, scrubbed, cleanup = sandbox.sandboxed_spawn_argv(
            argv, tier, env=env, strip_python_env=strip_python_env, **masks.options()
        )
    try:
        masks.confirm_cwd()
        return sandbox.run_limited(wrapped, env=scrubbed, **forwarded)
    finally:
        _remove_cleanup(cleanup)


async def _communicate_capped(
    proc: "asyncio.subprocess.Process", input: bytes | None, limit: int
) -> tuple[bytes, bytes]:
    """``proc.communicate(input)``, keeping at most *limit* bytes of each pipe.

    Both pipes are drained at once, as ``communicate`` drains them, so a child that
    fills one pipe while the other is read cannot deadlock. Raises
    :class:`_PipeOverflow` once either pipe passes *limit*, after stopping the other
    reads, so the caller's reap is the only reader left on the pipes.
    """
    kept = (bytearray(), bytearray())

    async def drain(stream: asyncio.StreamReader | None, buf: bytearray) -> None:
        if stream is None:
            return
        while chunk := await stream.read(_PIPE_CHUNK_BYTES):
            room = limit - len(buf)
            buf += chunk[:room]
            if len(chunk) > room:
                raise _PipeOverflow(limit, bytes(kept[0]), bytes(kept[1]))

    async def feed() -> None:
        stdin = proc.stdin
        if stdin is None:
            return
        try:
            if input:
                stdin.write(input)
                await stdin.drain()
        except (BrokenPipeError, ConnectionResetError):
            pass  # the child stopped reading its input; its output is still collected
        finally:
            stdin.close()

    tasks = [
        asyncio.ensure_future(drain(proc.stdout, kept[0])),
        asyncio.ensure_future(drain(proc.stderr, kept[1])),
        asyncio.ensure_future(feed()),
    ]
    try:
        await asyncio.gather(*tasks)
    except BaseException:
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        raise
    await proc.wait()
    return bytes(kept[0]), bytes(kept[1])


async def run_sandboxed_async(
    argv: list[str],
    *,
    mode: str = "standard",
    env: dict[str, str] | None = None,
    strip_python_env: bool = False,
    input: bytes | None = None,
    timeout: float | None = None,
    cwd: str | None = None,
    max_output_bytes: int | None = None,
    extra_hidden_dirs: Iterable[str | os.PathLike[str]] = (),
    hide_data_home_secrets: bool = False,
    hide_data_home: bool | AppContext = False,
    hide_kiro_home: bool = False,
    reap_group: bool = False,
) -> "subprocess.CompletedProcess[bytes]":
    """:func:`run_sandboxed` for an event loop, with output captured.

    The spawn is prepared off the loop (``sandboxed_spawn_argv_async``), started
    through ``kiro_crew.sandbox.create_subprocess_limited`` with the scrubbed
    environment and piped stdio, in a process group of its own on POSIX, and given
    *input*. Past *timeout*, or when the caller is cancelled, that group is killed,
    reaching a descendant that outlived the child, then the child is killed and
    reaped (``platform_compat.kill_and_reap``, its whole tree on Windows), and
    ``subprocess.TimeoutExpired`` (or the cancellation) propagates. A descendant
    that ``setsid()``-ed into a session of its own is outside the group. The
    cleanup path is removed on every outcome.

    *max_output_bytes* (seam level 17) caps what is kept of each of stdout and
    stderr. ``None``, the default, keeps everything, as before. Once either pipe
    passes the cap, the child is stopped and :class:`OutputLimitExceeded` is raised
    with what was kept, so a child that floods its pipes cannot grow this process.
    No exit of a capped run reads without a bound: past the cap, a timeout or a
    cancel, the cleanup kills as the uncapped one does but drains what is left in
    bounded reads and discards it. The cap only lowers what is returned: anything but
    a positive int raises ``ValueError`` before anything is prepared.

    *extra_hidden_dirs* (seam level 18) and *hide_data_home_secrets* (seam level 21)
    are checked and resolved as :func:`sandboxed_argv` does it, off the loop and before
    anything is prepared, and *hide_data_home* (seam level 71) and *hide_kiro_home* (seam
    level 94) as :func:`run_sandboxed` does it, *cwd* included.

    ``reap_group=True`` (seam level 82) kills that group when the child exits normally
    too, before this returns, so nothing the child left running in its group outlives
    the call. Both pipes are read while the child runs; once it exits the group is
    killed, and what is still in the pipes is read to their end under what is left of
    *timeout*, so a member left holding a pipe ends with the group instead of turning
    the run into a timeout. A descendant that ``setsid()``-ed is outside the group, as
    above. ``False``, the default, changes nothing. Anything but a bool raises
    ``TypeError``, and ``True`` raises ``ValueError`` on Windows, where the child has no
    process group of its own; both before anything is prepared.
    """
    cap = _checked_output_cap(max_output_bytes)
    reap = _checked_reap_group(reap_group)
    checked = _checked_mode(mode)
    await _platform.ensure_context_off_loop()
    tier = await _resolved_mode_off_loop(checked)
    masks = await _masks_off_loop(
        extra_hidden_dirs,
        tier,
        hide_data_home_secrets,
        hide_data_home,
        cwd,
        hide_kiro_home=hide_kiro_home,
    )
    with _prepare_refusals(masks):
        wrapped, scrubbed, cleanup = await sandbox.sandboxed_spawn_argv_async(
            argv, tier, env=env, strip_python_env=strip_python_env, **masks.options()
        )
    try:
        await masks.confirm_cwd_off_loop()
        proc = await sandbox.create_subprocess_limited(
            *wrapped,
            env=scrubbed,
            cwd=cwd if masks.cwd is None else masks.cwd,
            stdin=asyncio.subprocess.PIPE if input is not None else asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            # Its own process group on POSIX, so the timeout and cancel cleanup can
            # kill the child's descendants too.
            start_new_session=platform_compat.IS_POSIX,
        )
        group = platform_compat._isolated_group_of_live_child(
            proc.pid, reaped=proc.returncode is not None
        )
        if cap is None:
            read = proc.communicate(input)
            stop = _kill_tree
        else:
            read = _communicate_capped(proc, input, cap)
            stop = _stop_capped
        if reap:
            read = _read_then_reap_group(proc, read, group)
        try:
            stdout, stderr = await asyncio.wait_for(read, timeout)
        except asyncio.TimeoutError:
            await stop(proc, group)
            raise subprocess.TimeoutExpired(argv, timeout or 0.0) from None
        except _PipeOverflow as overflow:
            await stop(proc, group)
            raise OutputLimitExceeded(
                argv, overflow.limit, overflow.stdout, overflow.stderr
            ) from None
        except BaseException:
            await stop(proc, group)
            raise
        return subprocess.CompletedProcess(argv, proc.returncode or 0, stdout, stderr)
    finally:
        _remove_cleanup(cleanup)
