"""The one derivation of install shape → update capability.

Whether an update *can* be applied by the running process is a property of how
this copy was installed. Whether it *should* be applied without asking is a
property of channel and policy. Conflating the two is what makes an update UI
render impossible actions: a shape question (``isDesktop``) gets asked to answer
a consent question.

Every caller — the dashboard check endpoint, the apply endpoint, the CLI update
command — reads its answer from :func:`derive_capability` instead of probing the
environment itself, so the derivation cannot drift between them.

``mode`` describes the designed consent posture for a shape, not the behavior of
the legacy ``auto_update`` config key. What that key actually does on this
install is :func:`auto_update_effect`, the one derivation both the gateway's
unattended update loop and the dashboard status read.

Two fields specified for this contract are deliberately absent: ``state`` and
``progress`` describe an apply/drain lifecycle that does not exist yet, and
serving them as constants would advertise transitions a consumer could poll for
forever.
"""

from __future__ import annotations

import os
import subprocess
import sys
from dataclasses import dataclass, replace
from typing import Any

from kiro_crew._bootstrap import _source_checkout_root
from kiro_crew.beacon import baked_distribution, distribution
from kiro_crew.platform_compat import trusted_git_bin

#: Who owns replacing this install's bytes.
MANAGED_BY_ELECTRON = "electron"
MANAGED_BY_KIROCREW = "kirocrew"
MANAGED_BY_GIT = "git"
MANAGED_BY_CONTAINER = "container"
MANAGED_BY_COMMAND = "command"
MANAGED_BY_NONE = "none"

#: Consent posture. ``notify`` tells the user; it never applies on its own.
MODE_AUTO = "auto"
MODE_CONSENT = "consent"
MODE_NOTIFY = "notify"
MODE_NONE = "none"

#: Lifecycle of a *check*. ``succeeded`` is the only value that makes an
#: ``update_available`` verdict authoritative — see the honesty pair below.
CHECK_UNCHECKED = "unchecked"
CHECK_CHECKING = "checking"
CHECK_SUCCEEDED = "succeeded"
CHECK_FAILED = "failed"
CHECK_DEFERRED = "deferred"

#: Machine-readable failure classes for a check that could not reach a verdict.
#: A consumer that does not recognise a code must still render "the check
#: failed" rather than falling through to success.
ERR_FEED_UNREACHABLE = "feed_unreachable"
ERR_FEED_MALFORMED = "feed_malformed"
ERR_GIT_FETCH_FAILED = "git_fetch_failed"
ERR_GIT_READ_FAILED = "git_read_failed"
ERR_VERSION_UNPARSEABLE = "version_unparseable"
ERR_UNKNOWN = "unknown"

#: Why a shape has no verdict of its own. A deferral is not a failure: a desktop
#: bundle reporting "the app updates itself" has not malfunctioned, and
#: rendering it as an error is its own lie.
UNAVAILABLE_MANAGED_BY_APP = "managed_by_app"
UNAVAILABLE_MANAGED_BY_IMAGE = "managed_by_image"
#: A policy's update commands on Windows, which refuses every one of them
#: (``update_provider.commands_refused_here``).
UNAVAILABLE_COMMANDS_UNSUPPORTED = "commands_unsupported"

#: Human copy for the shapes this gateway does not update, keyed by
#: ``unavailable_reason``. Kept here rather than beside each consumer so the two
#: surfaces that show it cannot drift apart.
EXTERNALLY_MANAGED_MESSAGES = {
    UNAVAILABLE_MANAGED_BY_APP: (
        "Update via the desktop app's built-in updater (About → Check for updates)."
    ),
    UNAVAILABLE_MANAGED_BY_IMAGE: "Update by pulling a newer image (docker pull).",
    UNAVAILABLE_COMMANDS_UNSUPPORTED: (
        "This install's update commands do not run on Windows. "
        "Update it with the tool that installed it."
    ),
}

#: Distribution stamps whose code is replaced by something other than this
#: gateway. The desktop bundles EMBED this backend, so they execute this module
#: and must still defer: reading the CLI feed there compares against the wrong
#: release stream and then lights a badge pointing at a panel that says
#: "up to date".
#:
#: ``deb`` and ``rpm`` are the same desktop app packaged for Linux, so they
#: belong here rather than falling through to the wheel branch: their bytes are
#: replaced by the app's updater handing a package to dpkg or rpm, and a wheel
#: classification would offer this gateway's apply endpoint for a tree it cannot
#: touch.
#:
#: ``nsis`` is that same app on Windows, updated in-app by electron-updater's
#: ``NsisUpdater``. It belongs here for a sharper reason than the others: the
#: wheel branch's remediation is a POSIX ``curl … | sh`` line, and a Windows
#: shell cannot run it at all, so a Windows desktop install landing there is
#: handed a command that is not merely wrong but unrunnable.
_ELECTRON_DISTRIBUTIONS = frozenset({"dmg", "appimage", "deb", "rpm", "nsis"})
_CONTAINER_DISTRIBUTIONS = frozenset({"docker"})

#: Every stamp whose updates are owned elsewhere. Public because the policy
#: floor has to answer the badge question before any check has produced a
#: capability, and the stamp is the one input available with no I/O.
EXTERNALLY_MANAGED_STAMPS = _ELECTRON_DISTRIBUTIONS | _CONTAINER_DISTRIBUTIONS

_GIT_TIMEOUT_SECS = 5

#: What the gateway's unattended update loop does with an available update.
#: ``install``: with ``auto_update`` on, it builds the new version beside the
#: running install and leaves it staged for the next restart; it never restarts a
#: running gateway. ``notify``: it only tells the user, whatever ``auto_update``
#: says (because no route can install here, because the route replaces the
#: running tree in place, or because policy turns unattended installs off; the
#: route is left to a person's Update). ``mandatory``: a policy floor this build
#: is below stages it whatever ``auto_update`` says, where staging is possible.
#: ``unknown`` is the status surface's value before the first derivation; the
#: loop never sees it.
AUTO_EFFECT_INSTALL = "install"
AUTO_EFFECT_NOTIFY = "notify"
AUTO_EFFECT_MANDATORY = "mandatory"
AUTO_EFFECT_UNKNOWN = "unknown"

#: Which unattended apply path installs on this install.
AUTO_ROUTE_GIT = "git"
AUTO_ROUTE_WHEEL = "wheel"
AUTO_ROUTE_PROVIDER = "provider"

#: Environment variables that point git at a DIFFERENT repository than ``-C``
#: names. Left in place, ``GIT_DIR`` alone makes ``rev-parse --show-toplevel``
#: answer for an unrelated tree, which would classify a non-checkout as a
#: checkout and then let the apply path run ``git reset --hard`` against it.
_GIT_LOCATION_ENV = (
    "GIT_DIR",
    "GIT_WORK_TREE",
    "GIT_COMMON_DIR",
    "GIT_INDEX_FILE",
    "GIT_OBJECT_DIRECTORY",
    "GIT_CEILING_DIRECTORIES",
    "GIT_DISCOVERY_ACROSS_FILESYSTEM",
)


def _git_toplevel(root: str) -> str | None:
    """The working-tree root git reports for *root*, or ``None`` if it cannot say.

    ``None`` means INDETERMINATE, not "no": git is missing from PATH, the call
    timed out on a stale network mount, or the answer came back in a form this
    process cannot resolve to a real directory. Those cases must not be read as
    "this is not a checkout" — see :func:`is_git_worktree`.
    """
    env = {k: v for k, v in os.environ.items() if k not in _GIT_LOCATION_ENV}
    # PATH is NOT trusted to name the binary. A gateway's PATH legitimately leads
    # with agent-writable directories (a worktree venv's `bin`, `~/.local/bin`), and
    # this runs unattended on the boot check — a bare "git" would let a planted shim
    # execute with the gateway's environment. `trusted_git_bin` adds Git for
    # Windows' default install roots, since git is never in System32. `None`
    # (git is in none of those directories) is INDETERMINATE, the same as any other
    # answer this probe cannot obtain: `is_git_worktree` then falls back to the
    # on-disk repository markers, so a host that keeps git elsewhere loses the
    # authoritative answer but never loses the update path.
    git_bin = trusted_git_bin()
    if git_bin is None:
        return None
    try:
        proc = subprocess.run(
            # quotePath=false keeps a non-ASCII path from coming back as octal
            # escapes, which no path comparison could then resolve.
            [git_bin, "-c", "core.quotePath=false", "-C", root, "rev-parse", "--show-toplevel"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            # A path on Linux is BYTES, so a checkout can live somewhere that is not
            # valid UTF-8. Strict decoding raises there — caught below as a
            # ValueError, so it never escapes, but the answer would be thrown away
            # and detection would fall back to the on-disk marker heuristic.
            # surrogateescape round-trips those bytes instead, so git's
            # authoritative answer survives and `os.path.samefile` can still anchor
            # it to the requested root.
            errors="surrogateescape",
            timeout=_GIT_TIMEOUT_SECS,
            env=env,
            # The probe runs in the tree it is asking about, not in whatever
            # directory the gateway happened to inherit. ``-C`` already decides
            # what git answers for; this keeps the child's own working directory
            # from being an unrelated place (the operator's shell CWD, a test
            # runner's checkout). A *root* that cannot be entered raises OSError
            # here, which is the same INDETERMINATE answer git's own failure gave.
            cwd=root,
        )
    except (OSError, ValueError, subprocess.SubprocessError):
        # ValueError belongs here: a NUL byte in the path raises it rather than
        # OSError, and an uncaught one would propagate out of the derivation.
        return None
    if proc.returncode != 0:
        return None
    top = proc.stdout.strip()
    if not top or any(ch in top for ch in "\n\r\x00"):
        return None
    if not os.path.isdir(top):
        # git answered in a form this process cannot resolve — an MSYS-style
        # ``/c/Users/...`` under a Win32 interpreter, or a mangled encoding.
        return None
    return top


def _looks_like_a_repository(root: str) -> bool:
    """Does *root* carry the on-disk markers of a git working tree's own root?

    The fallback for when git cannot answer. Stricter than the presence of a
    ``.git`` entry, which is all the check this replaced ever asked: a real
    checkout has either a ``.git`` DIRECTORY containing ``HEAD``, or — for a
    linked worktree or a submodule — a ``.git`` FILE holding a ``gitdir:``
    pointer. A leftover or fabricated ``.git`` satisfies neither, so it is refused
    here as well as on the primary path.
    """
    entry = os.path.join(root, ".git")
    if os.path.isdir(entry):
        return os.path.exists(os.path.join(entry, "HEAD"))
    if os.path.isfile(entry):
        try:
            with open(entry, encoding="utf-8", errors="replace") as handle:
                head = handle.read(4096)
        except OSError:
            return False
        # git's own rule: the file STARTS with the marker. A leading newline is not
        # whitespace to be tolerated here — git rejects it, so a file that merely
        # contains the marker further in must not read as a checkout. The BOM is
        # stripped because some Windows git builds write one and str.strip() would
        # not remove it, which would refuse a legitimate worktree.
        head = head.lstrip("\ufeff")
        if not head.startswith("gitdir:"):
            return False
        target = head[len("gitdir:") :].strip()
        if not target:
            return False
        # The pointer has to point somewhere: a file that merely begins with the
        # marker is as stray as one that does not, and reading it as a checkout
        # would hand the apply path a tree git cannot operate on.
        pointed = target.splitlines()[0].strip()
        if not os.path.isabs(pointed):
            pointed = os.path.join(root, pointed)
        return os.path.isdir(pointed)
    return False


def is_git_worktree(root: str) -> bool:
    """Is *root* itself the top level of a git working tree?

    Asks git and anchors the answer to *root*, so a linked worktree and a
    submodule each answer for themselves while a directory whose ANCESTOR is a
    repository is rejected — a venv nested in a project tree, or a home
    directory that is itself a dotfiles repo, is not this install's checkout, and
    the boot-time git apply would otherwise reset a tree unrelated to it.

    **When git cannot answer, this degrades to the on-disk markers of a
    repository rather than to "not a checkout".** The distinction is
    load-bearing: misreading a real checkout as a wheel install takes away its
    update path entirely, and a broken updater cannot ship its own fix. Missing
    git binary, a hang on a stale mount, an unreadable answer, and a refusal such
    as dubious ownership all land here, and all of them updated fine on the
    weaker check this replaced. Stderr is deliberately NOT pattern-matched to
    separate a refusal from an absence: git's messages are localized, so the
    match would silently stop working under a non-English locale.

    Both paths stay ANCHORED at *root*, so ancestor capture is rejected either
    way. What neither path can do is tell this install's own checkout from an
    unrelated repository that ``KIROCREW_PROJECT_DIR`` happens to name — that
    needs a signal other than the path, which is what
    :func:`running_from_checkout` supplies on top of this probe.
    """
    if not root or "\x00" in root:
        return False
    # A relative path resolves against this process's working directory. That is
    # inherited behavior, not a choice — the check this replaced joined `.git`
    # onto the same relative value — so it is made explicit here rather than
    # rejected, which would take the update path away from an install configured
    # that way. A leading dash would be read by git as an option.
    root = os.path.abspath(root)
    if root.startswith("-"):
        return False

    top = _git_toplevel(root)
    if top is None:
        return _looks_like_a_repository(root)
    try:
        # Inode identity, not string equality: the two paths can differ by
        # symlink or by Windows short-vs-long form and still be one directory.
        return os.path.samefile(top, root)
    except OSError:
        return os.path.realpath(top) == os.path.realpath(root)


def running_from_checkout(root: str) -> bool:
    """Is *root* the checkout the ``kiro_crew`` package THIS process runs from?

    The signal :func:`is_git_worktree` cannot supply: that *root* is a real
    working tree says nothing about whether the running code came from it. A
    release install (a wheel in its own venv) whose ``KIROCREW_PROJECT_DIR``
    resolves onto a checkout — the CWD-walking project detection does exactly
    this when the gateway is launched from inside a clone — passes the path
    probe while its bytes are owned by the release feed. Classifying it as a
    git install misreports the version drift, and the apply endpoint would then
    ``git pull`` + ``pip install -e`` that clone, silently replacing the
    release install with whatever the clone contains.

    Delegates to :func:`kiro_crew._bootstrap._source_checkout_root`, which
    resolves where the imported package actually loads from: the repo root for
    an editable install or a ``PYTHONPATH=src`` dev run — the layouts whose
    bytes ``git pull`` genuinely updates — and ``None`` for anything resolving
    through an installed tree (a wheel's ``site-packages``, including a venv
    nested under an unrelated repository such as a dotfiles home). *root* must
    then be that same directory: a DIFFERENT checkout is exactly the
    misclassification this refuses.
    """
    if not root or "\x00" in root:
        return False
    checkout = _source_checkout_root()
    if checkout is None:
        return False
    target = os.path.abspath(root)
    try:
        # Inode identity, not string equality — same reasoning as the anchor
        # comparison in is_git_worktree.
        return os.path.samefile(str(checkout), target)
    except OSError:
        return os.path.realpath(str(checkout)) == os.path.realpath(target)


@dataclass(frozen=True)
class UpdateCapability:
    """What this install can do about updates, and who owns doing it."""

    supported: bool
    managed_by: str
    mode: str
    can_download: bool
    can_apply: bool
    requires_restart: bool
    unavailable_reason: str | None = None
    remediation: dict[str, str] | None = None

    @property
    def defers(self) -> bool:
        """Does another surface own this install's verdict as well as its bytes?"""
        return self.unavailable_reason is not None

    def for_channel(self, channel: str) -> "UpdateCapability":
        """This capability with any channel-dependent remediation re-pinned.

        The wheel remediation embeds the channel (``cli.sh … --channel <lane>``),
        and it is composed when the capability is DERIVED. A caller that reports a
        channel it read separately — the feed check does, because the feed URL needs
        it — would otherwise publish a channel and a command that disagree: the
        panel says "insider" while the command it offers moves the install to
        "stable". Copy-pasting it would silently change the user's release lane,
        which is worse than showing nothing.

        Only the wheel command carries a channel. A git checkout follows its remote
        and an externally managed install is told to use its own updater, so both
        are returned untouched.
        """
        if self.managed_by != MANAGED_BY_KIROCREW or self.remediation is None:
            return self
        if self.remediation.get("kind") != "command":
            return self

        # Function-local for the same cycle reason as the import in the factory.
        from kiro_crew.platform.update_layout import wheel_update_command

        repinned = dict(self.remediation)
        repinned["command"] = wheel_update_command(channel)
        return replace(self, remediation=repinned)

    def to_dict(self) -> dict[str, Any]:
        return {
            "supported": self.supported,
            "managed_by": self.managed_by,
            "mode": self.mode,
            "can_download": self.can_download,
            "can_apply": self.can_apply,
            "requires_restart": self.requires_restart,
            "unavailable_reason": self.unavailable_reason,
            "remediation": dict(self.remediation) if self.remediation is not None else None,
        }


def _command_remediation(message: str, command: str) -> dict[str, str]:
    return {"kind": "command", "message": message, "command": command}


#: Set to ``"1"`` by the test harness: its gateway imports the package from this
#: checkout without being installed from it, so the checkout is no install root.
NO_CHECKOUT_ROOT_ENV = "KIROCREW_UPDATE_NO_CHECKOUT_ROOT"


def default_install_root() -> str:
    """The root every update surface judges: the project dir, else the running checkout.

    A gateway started outside its clone with no saved project dir has the
    variable empty, and the checkout the package loads from is then the same
    root ``kirocrew update`` resolves; a release install has none and stays ``""``.
    :data:`NO_CHECKOUT_ROOT_ENV` withholds that fallback from a test-harness gateway.
    """
    proj = os.environ.get("KIROCREW_PROJECT_DIR", "")
    if proj or os.environ.get(NO_CHECKOUT_ROOT_ENV) == "1":
        return proj
    return str(_source_checkout_root() or "")


def derive_capability(
    *,
    install_root: str | None = None,
    dist: str | None = None,
) -> UpdateCapability:
    """Derive the capability contract for this install.

    *install_root* defaults to :func:`default_install_root` and *dist* to the
    value stamped into the package tree at packaging time.

    An externally managed stamp wins over a git working tree. A packaged app
    that happens to be pointed at a checkout is still updated by its own
    updater, and letting the checkout win would put the desktop lane back on the
    CLI release stream.

    Shapes are otherwise matched by EXCLUSION: wheels published before the
    distribution stamp existed carry no value and report the ``source`` default,
    so an ``== "wheel"`` allowlist would skip every already-released CLI install.
    """
    if dist is None:
        dist = distribution()
    if install_root is None:
        install_root = default_install_root()

    if dist in _ELECTRON_DISTRIBUTIONS and _headless_desktop_install(dist):
        # The Windows desktop bundle with no desktop app hosting it (decision entry
        # "a headless Windows desktop install updates from its gateway"): nothing
        # else can update it, so this gateway checks the app's feed and arms the
        # update, and the next start hands the signed installer to a helper. An
        # install carrying the EXTERNALLY-MANAGED marker is its owner's to update
        # and takes the deferring branch below. An overridden update source needs
        # the host's own ``kirocrew update``, so the dashboard is not offered the
        # apply there.
        from kiro_crew.platform.desktop_installer_update import source_overridden

        return UpdateCapability(
            supported=True,
            managed_by=MANAGED_BY_ELECTRON,
            mode=MODE_CONSENT,
            can_download=True,
            can_apply=not source_overridden(),
            requires_restart=True,
            remediation=_command_remediation(
                "Update this install from a terminal on the host.", "kirocrew update"
            ),
        )

    if dist in _ELECTRON_DISTRIBUTIONS:
        # ``can_apply`` answers for the process serving this contract, and that is
        # the gateway, whose apply endpoint is git-only. The Electron updater does
        # apply in-app, and the desktop About panel renders from its own IPC
        # channel; claiming the capability here would put a button in front of an
        # endpoint that refuses it.
        return UpdateCapability(
            supported=True,
            managed_by=MANAGED_BY_ELECTRON,
            mode=MODE_CONSENT,
            can_download=False,
            can_apply=False,
            requires_restart=True,
            unavailable_reason=UNAVAILABLE_MANAGED_BY_APP,
        )

    if dist in _CONTAINER_DISTRIBUTIONS:
        # supported, not unsupported: the UI is still allowed to show version
        # drift even though nothing here can act on it.
        return UpdateCapability(
            supported=True,
            managed_by=MANAGED_BY_CONTAINER,
            mode=MODE_NOTIFY,
            can_download=False,
            can_apply=False,
            requires_restart=True,
            unavailable_reason=UNAVAILABLE_MANAGED_BY_IMAGE,
            remediation={
                "kind": "image_pull",
                "message": EXTERNALLY_MANAGED_MESSAGES[UNAVAILABLE_MANAGED_BY_IMAGE],
                "command": "",
            },
        )

    if is_git_worktree(install_root) and running_from_checkout(install_root):
        # BOTH halves are required for the git lane. The worktree probe answers
        # "is this path a checkout"; provenance answers "is it THIS install's
        # checkout". A release install pointed at someone's clone (the CWD-derived
        # project dir does this) passes the first and must not take this branch:
        # its updates come from the release feed below, and the apply endpoint
        # would otherwise replace the install with the clone's contents.
        #
        # can_apply is true because ``POST /api/update`` genuinely applies on a
        # checkout: git fetch + reset + rebuild + restart. It answers only
        # "can the running process apply this", which is the question an
        # implementer reads it for.
        return UpdateCapability(
            supported=True,
            managed_by=MANAGED_BY_GIT,
            mode=MODE_NOTIFY,
            can_download=True,
            can_apply=True,
            requires_restart=True,
            remediation=_command_remediation(
                "Update this checkout from a terminal.", "kirocrew update"
            ),
        )

    # Function-local: update_layout imports this module for its own shape
    # detection, so importing it at module scope would close a cycle.
    from kiro_crew.platform.update_layout import release_channel, wheel_update_command

    return UpdateCapability(
        supported=True,
        managed_by=MANAGED_BY_KIROCREW,
        mode=MODE_NOTIFY,
        can_download=True,
        # Applying in-process would overwrite the bytes this gateway is
        # executing. The wheel engine that makes it survivable is a later phase.
        can_apply=False,
        requires_restart=True,
        remediation=_command_remediation(
            "Re-run the installer to upgrade.",
            wheel_update_command(release_channel()),
        ),
    )


@dataclass(frozen=True)
class AutoUpdateEffect:
    """The answer :func:`auto_update_effect` gives: what, which path, and why not."""

    effect: str
    #: The apply path that installs here, or ``None`` when nothing can. With
    #: ``notify`` a route is the path a person's Update takes; the loop never
    #: takes it by itself.
    route: str | None
    #: Why the loop does not install here by itself; empty when it does.
    reason: str = ""

    @property
    def blocked(self) -> bool:
        """The policy source pin is the reason: no path, manual ones included, may install."""
        return self.reason == _SOURCE_PIN_REASON

    @property
    def manual_only(self) -> bool:
        """The loop only notifies, but a person's Update still installs by :attr:`route`.

        The ``notify`` that keeps its route: ``updates.unattended_apply`` turned
        the unattended install off, or the route replaces the running tree in
        place; neither is the install shape failing.
        """
        return self.effect == AUTO_EFFECT_NOTIFY and self.route is not None


#: Default for :func:`auto_update_effect`'s ``provider``: resolve it from policy.
_RESOLVE_PROVIDER: Any = object()

#: The reason a route's update source fails the policy source pin.
_SOURCE_PIN_REASON = "the update source is not the one the security policy pins"

#: The reason a route that can install only notifies: ``updates.unattended_apply``.
_UNATTENDED_OFF_REASON = "the security policy turns off unattended installs"

#: The reason a route that replaces the running tree in place only notifies: the
#: gateway is never updated while it runs (decision entry "updates never restart a
#: running gateway").
_IN_PLACE_REASON = "it replaces the running install in place, so a person applies it"


def bundled_by_desktop_app(dist: str | None = None) -> bool:
    """Is this gateway the backend the desktop app bundles and launches?

    Read from the BAKED distribution stamp, the same check ``derive_capability``
    makes first, so it is a property of how this copy was packaged and nothing a
    running install can relabel. Independent of who owns the UPDATE: with a
    policy ``updates`` provider, ``managed_by`` reports ``command`` on the very
    same bundle (the provider is resolved before the desktop deferral), so a
    surface that needs "am I inside the app" cannot read that field for it. No
    I/O, so a status frame may call it.
    """
    return (baked_distribution() if dist is None else dist) in _ELECTRON_DISTRIBUTIONS


def runs_in_container() -> bool:
    """Is this gateway the one a container image ships?

    The baked stamp again, like :func:`bundled_by_desktop_app`, and for the same
    reason: ``managed_by`` reads ``command`` on a container too once a policy
    provider owns updates, and is empty before the first check. No I/O.
    """
    return baked_distribution() in _CONTAINER_DISTRIBUTIONS


def _headless_desktop_install(dist: str) -> bool:
    """The Windows desktop bundle with no desktop app hosting its gateway and no owner's marker."""
    from kiro_crew.platform.desktop_installer_update import headless_desktop_install

    return headless_desktop_install(dist)


def _installer_runs_here() -> bool:
    """The managed venv is cli.sh's, a POSIX install; the seam tests pin this."""
    return sys.platform != "win32"


def _git_route(root: str) -> tuple[str | None, str]:
    """The unattended git apply's STATIC gates, read with the helpers it uses."""
    from kiro_crew import platform_compat
    from kiro_crew.platform.update_governance import (
        _git,
        git_command_env,
        is_primary_branch,
        repo_exec_config_reason,
        resolve_remote_url,
        tracks_upstream,
        update_blocked_reason,
    )

    if platform_compat.trusted_git_bin() is None:
        return None, "no trustworthy git outside PATH"
    branch = _git(root, "rev-parse", "--abbrev-ref", "HEAD")
    if not branch:
        return None, "the current branch could not be read"
    if not is_primary_branch(branch):
        label = "a detached HEAD" if branch == "HEAD" else branch
        return None, f"{label} is not a primary branch"
    if repo_exec_config_reason(root):
        return None, "the repository names a program git would run during the update"
    if not tracks_upstream(root, branch):
        return None, f"{branch} does not track origin/{branch}"
    # The route this judges is the gateway's auto-update, whose fetch runs under
    # `git_command_env()`: judge the URL that isolated fetch will connect to.
    if update_blocked_reason(
        resolve_remote_url(root, fetch_env=git_command_env(), remote="origin")
    ):
        return None, _SOURCE_PIN_REASON
    return AUTO_ROUTE_GIT, ""


def _runs_from_managed_venv() -> bool:
    """Whether the cli.sh-managed venv serves this process (layout stats only)."""
    from kiro_crew.platform.wheel_engine import running_from_managed_venv

    return running_from_managed_venv()


def _wheel_route() -> tuple[str | None, str]:
    """The unattended shadow apply's STATIC gates (``wheel_apply.preflight_bases``)."""
    from kiro_crew.platform.update_governance import update_blocked_reason
    from kiro_crew.platform.update_layout import cdn_bases, cdn_bases_are_safe
    from kiro_crew.platform_compat import trusted_system_bin

    # The pin first, as that preflight runs it: it refuses `kirocrew update` on
    # every wheel install too, so no other reason may stand in for it.
    if any(update_blocked_reason(base) for base in cdn_bases()):
        return None, _SOURCE_PIN_REASON
    if not _installer_runs_here():
        return None, "the install script's self-updating environment is macOS and Linux only"
    if not trusted_system_bin("openssl"):
        # The engine verifies the signed manifest with a trusted openssl and
        # refuses rather than fall back to a bare name, so a host with none
        # cannot install unattended at all.
        return None, "no trusted openssl outside PATH to verify the signed release"
    if not _runs_from_managed_venv():
        return None, (
            "only the install script's own environment updates itself, not a pip or pipx install"
        )
    if not cdn_bases_are_safe():
        return None, "the CDN base is not a safe HTTPS URL"
    return AUTO_ROUTE_WHEEL, ""


def auto_update_effect(
    *,
    install_root: str | None = None,
    dist: str | None = None,
    provider: Any = _RESOLVE_PROVIDER,
    running_version: str | None = None,
    git_probes: bool = True,
) -> AutoUpdateEffect | None:
    """What an available update leads to on this install, and by which path.

    Derived from install shape and policy alone, so it is known before any
    check has run: a policy provider owns the update when one is configured,
    and can install only with an ``apply_command`` it can run; a git checkout
    and a managed venv install only past their unattended path's static gates
    (dynamic ones, such as the git path's "a release, not just new commits",
    stay with the update itself); anything else is updated elsewhere. A build
    below the policy floor is ``mandatory`` wherever a path can install. Above
    the floor, a policy with ``updates.unattended_apply: false`` makes a path
    that can install ``notify`` and keeps its route, so a person's Update (and
    the ``can_apply`` the dashboard reads off the route) still works.

    Blocking I/O (git, policy, the filesystem): call it off the event loop.
    *provider* defaults to the policy's; pass ``None`` when the caller already
    knows there is none.

    ``git_probes=False`` answers only where no git subprocess is needed -- the
    packaged shapes from their baked stamp, a policy provider from the
    boot-frozen pins, and every install not running from a source checkout from
    the installer route's own gates -- and returns ``None`` for a checkout,
    whose branch and remote only git can report. A status surface serving a frame before the update loop's
    first derivation uses it, so a shape whose answer is already knowable is
    never reported as unknown.
    """
    if provider is _RESOLVE_PROVIDER:
        from kiro_crew.platform.update_provider import resolve_provider

        provider = resolve_provider()
    route: str | None
    if provider is not None:
        # A provider predating ``can_apply`` applies whenever asked, as before.
        if getattr(provider, "can_apply", lambda: True)():
            route, reason = AUTO_ROUTE_PROVIDER, ""
        else:
            route, reason = None, "the policy's apply_command is missing or cannot run here"
    elif (stamp := distribution() if dist is None else dist) in EXTERNALLY_MANAGED_STAMPS:
        # The baked stamp, so this one needs no I/O except on the Windows desktop
        # bundle, whose marker check reads its install. A headless one is updated
        # by a person's Update and restart only: its installer replaces the tree
        # the gateway runs from.
        if stamp in _ELECTRON_DISTRIBUTIONS and _headless_desktop_install(stamp):
            route, reason = None, _IN_PLACE_REASON
        else:
            route, reason = None, "its own updater owns this install"
    elif not git_probes and _source_checkout_root() is None:
        # Not running from a source checkout, so the git route cannot apply and
        # the answer is the installer route's, which needs no git: a managed
        # venv installs, a pipx or bare venv only notifies.
        route, reason = _wheel_route()
    elif not git_probes:
        # A checkout: its branch and remote are what git alone can report.
        return None
    else:
        if install_root is None:
            install_root = default_install_root()
        managed_by = derive_capability(install_root=install_root, dist=dist).managed_by
        if managed_by == MANAGED_BY_GIT:
            route, reason = _git_route(install_root)
        elif managed_by == MANAGED_BY_KIROCREW:
            route, reason = _wheel_route()
        else:
            route, reason = None, "its own updater owns this install"
    if route is None:
        return AutoUpdateEffect(AUTO_EFFECT_NOTIFY, None, reason)

    from kiro_crew.platform.update_governance import unattended_apply_allowed, update_required

    if running_version is None:
        import kiro_crew

        running_version = kiro_crew.__version__
    if update_required(running_version):
        return AutoUpdateEffect(AUTO_EFFECT_MANDATORY, route)
    if not unattended_apply_allowed():
        return AutoUpdateEffect(AUTO_EFFECT_NOTIFY, route, _UNATTENDED_OFF_REASON)
    if route != AUTO_ROUTE_WHEEL:
        # A git reset or a policy command rewrites the tree this process serves
        # from, which is the very disturbance a running gateway must not get. Only
        # the managed venv builds beside it.
        return AutoUpdateEffect(AUTO_EFFECT_NOTIFY, route, _IN_PLACE_REASON)
    return AutoUpdateEffect(AUTO_EFFECT_INSTALL, route)


__all__ = [
    "AUTO_EFFECT_INSTALL",
    "AUTO_EFFECT_MANDATORY",
    "AUTO_EFFECT_NOTIFY",
    "AUTO_EFFECT_UNKNOWN",
    "AUTO_ROUTE_GIT",
    "AUTO_ROUTE_PROVIDER",
    "AUTO_ROUTE_WHEEL",
    "AutoUpdateEffect",
    "auto_update_effect",
    "bundled_by_desktop_app",
    "CHECK_CHECKING",
    "CHECK_DEFERRED",
    "CHECK_FAILED",
    "CHECK_SUCCEEDED",
    "CHECK_UNCHECKED",
    "ERR_FEED_MALFORMED",
    "ERR_FEED_UNREACHABLE",
    "ERR_GIT_FETCH_FAILED",
    "ERR_GIT_READ_FAILED",
    "ERR_UNKNOWN",
    "ERR_VERSION_UNPARSEABLE",
    "EXTERNALLY_MANAGED_MESSAGES",
    "EXTERNALLY_MANAGED_STAMPS",
    "MANAGED_BY_COMMAND",
    "MANAGED_BY_CONTAINER",
    "MANAGED_BY_ELECTRON",
    "MANAGED_BY_GIT",
    "MANAGED_BY_KIROCREW",
    "MANAGED_BY_NONE",
    "MODE_AUTO",
    "MODE_CONSENT",
    "MODE_NONE",
    "MODE_NOTIFY",
    "UNAVAILABLE_COMMANDS_UNSUPPORTED",
    "UNAVAILABLE_MANAGED_BY_APP",
    "UNAVAILABLE_MANAGED_BY_IMAGE",
    "UpdateCapability",
    "derive_capability",
    "is_git_worktree",
    "running_from_checkout",
    "runs_in_container",
]
