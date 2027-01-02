"""Per-application AppArmor profile granting the gateway unprivileged userns.

Ubuntu >= 23.10 ships ``kernel.apparmor_restrict_unprivileged_userns=1``, which
moves any process that creates a user namespace into a restricted AppArmor
profile carrying no ``CAP_SYS_ADMIN``. KiroCrew's Linux sandbox needs a user
namespace *and then* a mount namespace, so the second ``unshare`` gets EPERM and
``wrap_argv()`` fail-closes — correctly refusing to run the agent unisolated.

The distro-sanctioned remedy is a **per-application AppArmor profile** granting
``userns``, not a kernel-wide sysctl rollback. ``/etc/apparmor.d/`` on a stock
Ubuntu already ships exactly this for every application in the same position
(``bwrap-userns-restrict``, ``chrome``, ``chromium``, ``brave``, ``buildah``,
``ch-run``, ``QtWebEngineProcess``, ``1password``, ``Discord``). KiroCrew was the
outlier.

**Why a NAMED profile ATTACHED to the launcher script, not the interpreter, and
not systemd's ``AppArmorProfile=`` alone.** Two other designs do not work:

1. *Attach to the interpreter.* ``~/.kiro/crew-venv/bin/python3`` is a *symlink*
   to the system interpreter (verified on Ubuntu 26.04: it resolves to
   ``/usr/bin/python3``), and AppArmor matches an attachment against the path the
   kernel resolves, not the symlink. A profile attached to the venv path would
   never match, while one attached to ``/usr/bin/python3`` would grant ``userns``
   to **every Python process on the machine**.
2. *Name-only profile, applied by systemd's ``AppArmorProfile=`` alone, no
   attachment path at all.* This confines exactly one unit and does not depend on
   how the interpreter is resolved, so it looks like the right fix. It does not
   work: a live failure traced via ``/proc/<pid>/attr/current`` and the kernel
   audit log shows that
   ``AppArmorProfile=`` labels only the literal top-level unit PID
   (``change_onexec`` "converted to stacking"). The gateway's sandbox probe
   (``sandbox_probe.py``'s ``_probe_child_sequence``) runs in a **different PID**
   reached through the launcher's own exec chain, and that PID was still
   ``unconfined`` in the audit trail at the moment it called ``unshare()`` — the
   stacking never propagated that far down, reproducing identically across a
   systemd-managed service, a bare foreground launch, and ``aa-exec -p`` (which
   stacks the top PID correctly and STILL fails downstream). Worse: with a
   path-attached profile installed *and* ``AppArmorProfile=`` still present in the
   unit, the directive's ``change_onexec`` appears to take precedence over the
   kernel's automatic path attachment and silently wins, so the two mechanisms
   are mutually exclusive in practice, not merely redundant.

The fix is to attach the profile **by path to the
fully-resolved launcher script** — not the interpreter, not any symlink in the
chain (``~/.local/bin/kirocrew`` → ``~/.kiro/crew-venv/bin/kirocrew``, itself a
shebang script naming the shared interpreter) — and to drop
``AppArmorProfile=`` from the unit entirely once the profile is path-attached.
Kernel-side automatic path attachment applies at every ``execve()`` in the
launcher's chain and is inherited by a forked-not-exec'd child (the probe),
which is exactly the propagation the systemd directive was missing. The launcher
script is a per-install, non-symlinked file, narrower in scope than the shared
interpreter, since only the kirocrew entry point gets ``userns``, not every
uv-managed tool sharing that Python build. :func:`validate_exec_path` (below,
shared with the AppImage launcher case) enforces that this attachment path
cannot be a shared interpreter, cannot live under a world-writable directory,
and cannot be substitutable by another local user.

The managed install's launcher does not stay at one resolved path, though:
every update installs the next version as a sibling tree
(``crew-venv-<version>``) and repoints ``crew-venv-current`` at it, so the file
``ExecStart`` resolves to changes with each update. A launcher in one of those
trees is attached as ``<parent>/crew-venv-*/bin/kirocrew``, or as
``<parent>/crew-venv{,-*}/bin/kirocrew`` when the installer's own fixed venv
qualifies too (:func:`service_attachment`), which the kernel matches against
every version's launcher, so an update or an installer re-run keeps the profile
applying with no re-run of ``kirocrew service install``.

The gate is deliberately **mechanism-based, never distro-based**: Ubuntu
derivatives (Pop!_OS, Mint, Zorin, elementary) inherit the restriction and would
be missed by an ID check, and Debian 13 ships AppArmor *without* the restriction
so it must be left alone. Every check below must pass or the profile is skipped.

Nothing here may ever fail an install: a gateway that runs without the profile is
the status quo, whereas an install that aborts because a hardening step failed is
a regression. All entry points return a result and warn; they do not raise.
"""

from __future__ import annotations

import errno
import logging
import os
import re
import shlex
import subprocess
import sys
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

from kiro_crew import platform_compat

if TYPE_CHECKING:
    from kiro_crew.platform.wheel_engine_layout import ManagedVenvLayout

logger = logging.getLogger(__name__)

# The profile is named, with no attachment path, and applied by systemd. Keep the
# filename and the profile name identical so `apparmor_parser -R` on the file
# removes the same profile the unit names.
PROFILE_NAME = "kirocrew-userns"
PROFILE_PATH = Path("/etc/apparmor.d") / PROFILE_NAME

# Read the knob through /proc rather than shelling out to `sysctl`: it avoids a
# PATH-dependent subprocess and returns the same value.
_SYSCTL_PATH = Path("/proc/sys/kernel/apparmor_restrict_unprivileged_userns")
_LSM_PATH = Path("/sys/kernel/security/lsm")
# The abi the profile declares must name a file this host actually ships. It
# tracks the POLICY files, not the parser version: Ubuntu 25.10 has
# apparmor_parser 5.x but only abi/3.0 and abi/4.0 on disk, so pinning the abi
# to the parser major makes the profile fail to load with "Could not open
# 'abi/5.0'". Highest available wins; with none, the abi line is omitted and the
# parser falls back to its own default.
_ABI_DIR = Path("/etc/apparmor.d/abi")

# The `userns,` rule this profile depends on needs AppArmor 4.x or newer. On an
# older parser the profile would fail to compile, so skip rather than warn later.
_MIN_PARSER_MAJOR = 4

_VERSION_RE = re.compile(r"(\d+)\.(\d+)")


@dataclass(frozen=True)
class ProfileOutcome:
    """What an install/uninstall attempt did, for the CLI to report."""

    changed: bool
    message: str
    # False when a step failed. The caller still continues — this only decides
    # whether the message is printed as a warning.
    ok: bool = True


# Anything this module hands to sudo MUST be resolved from a trusted system
# directory, never through $PATH. `shutil.which` honours the invoking user's
# PATH, so a writable directory early in it would let an unprivileged user get a
# fake `apparmor_parser` executed as root by `kirocrew service install` — a local
# privilege escalation introduced by, of all things, a hardening step. Mirrors the
# existing provider-CLI rule in security.md: canonical, root-owned, and not
# writable by anyone but root.
_TRUSTED_BIN_DIRS = ("/usr/sbin", "/sbin", "/usr/bin", "/bin")


def _resolve_trusted(name: str) -> str | None:
    """Absolute path to *name* in a trusted system dir, or None.

    Rejects a symlink chain that leaves the trusted set, anything not owned by
    root, and anything group- or world-writable. Returning None makes the caller
    skip its step rather than run something it cannot vouch for.
    """
    for directory in _TRUSTED_BIN_DIRS:
        candidate = Path(directory) / name
        try:
            resolved = candidate.resolve(strict=True)
            if not any(
                resolved == Path(d) / resolved.name or str(resolved).startswith(d + "/")
                for d in _TRUSTED_BIN_DIRS
            ):
                continue  # symlink escaped the trusted set
            info = resolved.stat()
        except (OSError, RuntimeError):  # RuntimeError: a symlink loop before 3.13
            continue
        if info.st_uid != 0:
            continue  # not root-owned
        if info.st_mode & 0o022:
            continue  # group- or world-writable
        return str(resolved)
    return None


def userns_restricted() -> bool:
    """True when this kernel restricts unprivileged user namespaces via AppArmor.

    The sysctl **existing and equalling 1** is the discriminator for the whole
    feature. Absent (Debian 13, older kernels) or 0 (operator already relaxed it)
    means there is nothing for this profile to fix.
    """
    try:
        return _SYSCTL_PATH.read_text(encoding="utf-8").strip() == "1"
    except OSError:
        return False


def apparmor_is_active() -> bool:
    """True when AppArmor is one of the kernel's active LSMs.

    Presence of AppArmor is necessary but NOT sufficient — Debian 13 has AppArmor
    loaded and is unaffected — so this is only ever one half of the gate.
    """
    try:
        return "apparmor" in _LSM_PATH.read_text(encoding="utf-8").split(",")
    except OSError:
        return False


def parser_path() -> str | None:
    """Trusted absolute path to ``apparmor_parser``, or None.

    Resolved from a fixed system-directory list, NOT $PATH — this path is handed
    to sudo, so a PATH-controlled binary here would run as root.
    """
    return _resolve_trusted("apparmor_parser")


def parser_version(parser: str) -> tuple[int, int] | None:
    """``(major, minor)`` of ``apparmor_parser``, or None if it cannot be read."""
    try:
        proc = subprocess.run(
            [parser, "--version"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",  # a stray byte must not crash status or install
            timeout=10,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    match = _VERSION_RE.search(proc.stdout or proc.stderr or "")
    if not match:
        return None
    return (int(match.group(1)), int(match.group(2)))


class BlockedReason(str):
    """A ``should_install`` reason for a host that needs the profile but cannot get it."""


def parser_remedy(then: str = "run the same command again") -> str:
    """The fix for an unusable parser.

    It names no command: the operator may have used the bundled CLI path, a port
    override or an app path that needs checking, so the caller says what to do next.
    """
    return (
        "Install or upgrade the apparmor package (apparmor_parser 4.x or newer), "
        f"then {then}."
    )


_STATUS_REMEDY = parser_remedy("install the launcher profile")


def skipped_outcome(reason: str) -> ProfileOutcome:
    """The outcome for ``should_install`` saying no: not needed, or needed but blocked."""
    if isinstance(reason, BlockedReason):
        return ProfileOutcome(
            False,
            f"AppArmor profile cannot be installed: {reason}. {parser_remedy()}",
            ok=False,
        )
    return ProfileOutcome(False, f"AppArmor profile not needed: {reason}")


def should_install() -> tuple[bool, str]:
    """Whether this host needs the profile, plus a reason to print either way.

    Ordered cheapest-first so a non-Ubuntu host does no subprocess work at all.
    A host that restricts user namespaces but has no usable parser returns a
    :class:`BlockedReason`, so callers can tell "needed but cannot be done" from
    "not needed".
    """
    if not apparmor_is_active():
        return (False, "AppArmor is not an active LSM on this kernel")
    if not userns_restricted():
        return (
            False,
            "kernel.apparmor_restrict_unprivileged_userns is not 1, "
            "so unprivileged user namespaces are not restricted",
        )
    parser = parser_path()
    if parser is None:
        return (False, BlockedReason("apparmor_parser is not installed"))
    version = parser_version(parser)
    if version is None:
        return (False, BlockedReason(f"could not read the version of {parser}"))
    if version[0] < _MIN_PARSER_MAJOR:
        return (
            False,
            BlockedReason(
                f"apparmor_parser {version[0]}.{version[1]} is older than "
                f"{_MIN_PARSER_MAJOR}.x, which the 'userns' rule requires"
            ),
        )
    return (True, f"AppArmor {version[0]}.{version[1]} with userns restricted")


def detect_abi() -> str | None:
    """Highest numeric abi file present, e.g. ``"4.0"``; None when none exist."""
    try:
        names = [entry.name for entry in _ABI_DIR.iterdir()]
    except OSError:
        return None
    versions: list[tuple[int, int]] = []
    for name in names:
        match = re.fullmatch(r"(\d+)\.(\d+)", name)
        if match:
            versions.append((int(match.group(1)), int(match.group(2))))
    if not versions:
        return None
    best = max(versions)
    return f"{best[0]}.{best[1]}"


# Comment paragraphs shared verbatim by both rendered profiles, so the two
# cannot drift apart in what they tell the operator the grant is.
_GRANT_COMMENT = """# This profile grants ONE permission: creating an unprivileged user namespace.
# Kiro Crew's Linux sandbox isolates the agent by entering a user namespace and
# then a mount namespace, over-mounting credential paths such as ~/.aws and
# ~/.ssh. On Ubuntu >= 23.10, kernel.apparmor_restrict_unprivileged_userns=1
# blocks that second step, so Kiro Crew fail-closes and refuses to run the agent
# rather than run it unisolated.
#
"""

_FLAGS_COMMENT = """# flags=(unconfined) means this profile restricts nothing else; it is the same
# shape /etc/apparmor.d/chrome and /etc/apparmor.d/brave use.
#
"""


def _render_attached_profile(
    abi: str | None, profile_name: str, exec_path: Path | str, comment_block: str
) -> str:
    """Structural body shared by both rendered profiles.

    Both profiles are the same object — one ``userns`` grant, attached to one
    validated executable path, restricting nothing else (``flags=(unconfined)``,
    the same shape stock Ubuntu uses for ``chrome`` / ``brave``). They differ
    only in name and in the prose naming which install command owns them, so
    both render through this one function instead of carrying two rule bodies
    that must be kept in sync by hand.

    ``exec_path`` must already have passed :func:`validate_exec_path`; it is
    quoted so a path containing spaces still parses.

    ``abi`` names a policy abi file this host actually ships (see
    :func:`detect_abi`) — declaring one that is absent makes the profile fail to
    load. When None the line is omitted and the parser uses its default.
    """
    abi_line = f"abi <abi/{abi}>,\n\n" if abi else ""
    return f"""{comment_block}{abi_line}include <tunables/global>

profile {profile_name} "{exec_path}" flags=(unconfined) {{
  userns,

  # Site-specific additions and overrides. See local/README for details.
  include if exists <local/{profile_name}>
}}
"""


def render_profile(abi: str | None, exec_path: Path | str) -> str:
    """Render the service profile, attached to the launcher script.

    ``exec_path`` is the attachment :func:`service_attachment` chose for the
    venv launcher script already validated by :func:`validate_exec_path`: that
    file's resolved path, or the glob naming the launcher of every versioned
    tree of the managed install (and of the installer's venv beside them). See
    the module docstring for why an unattached, systemd-``AppArmorProfile=``-only
    profile does not actually confine the gateway's sandbox probe.
    """
    comment = f"""# Managed by Kiro Crew — regenerated by `kirocrew service install`.
#
{_GRANT_COMMENT}# It is ATTACHED to the launcher script at {exec_path} (#3463): the
# kernel applies an attachment at every execve() in that path's chain and the
# attachment is inherited by a forked-not-exec'd child, which is what the
# gateway's sandbox probe needs and a bare systemd AppArmorProfile= transition
# does not provide (it only labels the unit's own top-level PID). The kernel
# matches the path the launcher resolves to, where a * matches within one path
# component: an update installs each version as its own crew-venv-<version>
# tree, so an attachment naming crew-venv-* keeps applying after an update, and
# one that also names the installer's own crew-venv keeps applying after an
# installer re-run.
# Moving the install anywhere else silently stops this profile from applying;
# `kirocrew service install` re-renders it against the current path on every
# run. Do NOT attach this to the shared interpreter behind the launcher's
# shebang (a symlink to the system python) — that would grant this permission
# to every Python process on the host; the launcher script itself is the one
# stable, per-install, non-symlinked target.
#
{_FLAGS_COMMENT}# Removing this file re-breaks Kiro Crew's sandbox on this host: the gateway
# will refuse to spawn the agent instead of running it without isolation.
# `kirocrew service uninstall` removes it for you.
"""
    return _render_attached_profile(abi, PROFILE_NAME, exec_path, comment)


def validate(parser: str, text: str) -> tuple[bool, str]:
    """Parse the profile WITHOUT loading it. Returns ``(ok, detail)``.

    Mirrors the generate-then-validate shape ``sandbox.py`` already uses for the
    macOS Seatbelt profile: write to a temp file, ask the real tool, check the rc.
    ``--skip-cache`` is required because writing ``/var/cache/apparmor`` needs
    root and this runs before any privileged step.
    """
    tmp = None
    try:
        with tempfile.NamedTemporaryFile(
            "w", suffix=".aa", prefix="kirocrew_profile_", delete=False, encoding="utf-8"
        ) as handle:
            handle.write(text)
            tmp = handle.name
        proc = subprocess.run(
            [parser, "-Q", "--skip-cache", tmp],
            capture_output=True,
            text=True, encoding="utf-8",
            timeout=30,
        )
        detail = (proc.stderr or proc.stdout or "").strip()
        return (proc.returncode == 0, detail)
    except (OSError, subprocess.SubprocessError) as exc:
        return (False, str(exc))
    finally:
        if tmp:
            try:
                Path(tmp).unlink()
            except OSError:
                pass


# A probe that mirrors what the gateway actually needs: the launcher's split
# unshare sequence. Run INSIDE the profile via aa-exec, because the process doing
# the install is not itself confined by it (the profile is path-attached and the
# kernel applies it at execve() of the launcher), so
# probing here would report the unpatched host and look like a failure.
# A SELF-CONTAINED replica of the launcher's split unshare sequence. It must not
# import kiro_crew: this runs under sudo, and importing our own package would
# execute user-writable site-packages as root. Only the stdlib and a constant
# string, so nothing user-controlled is evaluated with privilege.
_VERIFY_SNIPPET = (
    "import ctypes,ctypes.util,os,sys\n"
    "l=ctypes.CDLL(ctypes.util.find_library('c'),use_errno=True)\n"
    "l.unshare.argtypes=[ctypes.c_int]\n"
    "u,g=os.getuid(),os.getgid()\n"
    "r,w=os.pipe()\n"
    "p=os.fork()\n"
    "if p==0:\n"
    " os.close(r)\n"
    " ctypes.set_errno(0)\n"
    " if l.unshare(0x10000000)!=0: os._exit(90)\n"
    " os.write(w,b'x'); os.close(w)\n"
    " import time; time.sleep(2)\n"
    " os._exit(91)\n"
    "os.close(w)\n"
    "ok=os.read(r,1)==b'x'\n"
    "if ok:\n"
    " try:\n"
    "  open('/proc/%d/setgroups'%p,'w').write('deny')\n"
    "  open('/proc/%d/uid_map'%p,'w').write('%d %d 1'%(u,u))\n"
    "  open('/proc/%d/gid_map'%p,'w').write('%d %d 1'%(g,g))\n"
    " except OSError: ok=False\n"
    "os.kill(p,9); os.waitpid(p,0)\n"
    "if not ok: sys.exit(1)\n"
    "c=os.fork()\n"
    "if c==0:\n"
    " ctypes.set_errno(0)\n"
    " if l.unshare(0x10000000)!=0: os._exit(92)\n"
    " ctypes.set_errno(0)\n"
    " os._exit(0 if l.unshare(0x00020000)==0 else 93)\n"
    "sys.exit(0 if os.waitstatus_to_exitcode(os.waitpid(c,0)[1])==0 else 1)\n"
)


def verify_enforcement(
    sudo_capture, uid: int, gid: int, profile_name: str = PROFILE_NAME
) -> tuple[bool, str | None]:
    """Confirm the loaded profile GRANTS userns. ``(ok, problem)``; problem None if ok.

    ``profile_name`` selects which loaded profile to enter, so the service profile
    and the direct-launch profile share one verification rather than growing a
    second, subtly different copy. ``aa-exec -p`` names a loaded profile whether or
    not it carries an attachment path, so this works for both shapes.

    Three constraints shape this, and getting any of them wrong is a real bug:

    1. **It needs privilege to ENTER the profile.** ``aa_change_onexec()`` into a
       named profile is not permitted for an ordinary unconfined user, and
       ``aa-exec`` does not fail loudly when it cannot transition — it execs the
       command unconfined, so an unprivileged attempt returns a false NEGATIVE
       (verified on Ubuntu 26.04).
    2. **It must NOT run anything user-writable as root.** So the interpreter is a
       trusted system ``python3``, never ``sys.executable`` (the venv python is
       user-writable), and the payload is a constant stdlib snippet that does not
       import kiro_crew — otherwise ``sudo`` would execute user-controlled
       site-packages. A trusted interpreter is not enough on its own: it runs
       with ``-I`` so the working directory, user site and ``PYTHON*``
       variables cannot inject code ahead of the payload.
    3. **The probe itself must run UNPRIVILEGED**, or it proves nothing: root may
       be permitted to create namespaces regardless of the restriction, so a
       root-side success would not tell us the gateway's user can. ``setpriv``
       drops back to the invoking uid/gid inside the profile before the probe.

    A missing tool yields ``(False, "could not verify: ...")`` — inconclusive, not
    a claim of failure, and never fatal.
    """
    aa_exec = _resolve_trusted("aa-exec")
    setpriv = _resolve_trusted("setpriv")
    python3 = _resolve_trusted("python3")
    missing = [
        name
        for name, path in (("aa-exec", aa_exec), ("setpriv", setpriv), ("python3", python3))
        if path is None
    ]
    if missing:
        return (False, f"could not verify enforcement: {', '.join(missing)} not found in a trusted system directory")
    try:
        rc, output = sudo_capture(
            aa_exec,
            "-p",
            profile_name,
            "--",
            setpriv,
            f"--reuid={uid}",
            f"--regid={gid}",
            "--clear-groups",
            "--",
            python3,
            # Isolated mode: this python runs as root under `sudo
            # kirocrew service install`. -I keeps the caller's working
            # directory off sys.path and ignores the user site and every
            # PYTHON* variable, so a planted ctypes.py, .pth line,
            # sitecustomize or PYTHONPATH entry cannot run before the payload.
            "-I",
            "-c",
            _VERIFY_SNIPPET,
        )
    except Exception as exc:  # noqa: BLE001 - verification must never raise
        return (False, f"could not verify enforcement: {exc}")
    if rc == 0:
        return (True, None)
    return (False, output.strip() or "the namespace probe still fails inside the profile")


def install(
    sudo_install_file,
    sudo_run,
    sudo_capture,
    uid: int,
    gid: int,
    exec_path: str,
    expected_uid: int | None = None,
) -> ProfileOutcome:
    """Generate, validate, load and verify the profile. NEVER raises.

    ``sudo_install_file(text, dest)`` and ``sudo_run(*argv)`` are injected so this
    reuses the caller's existing privileged helpers — the same ones that already
    write the systemd unit — rather than inventing a second escalation path, and
    so tests can drive the whole flow without touching the real host.

    ``exec_path`` is resolved and validated (:func:`validate_exec_path`,
    forwarding ``expected_uid``) and the profile is ATTACHED to the result, or
    to every versioned tree's launcher when the result is one of them
    (:func:`service_attachment`). See
    the module docstring for why the service profile needs this
    instead of relying on ``AppArmorProfile=`` alone. A validation failure
    returns a clean, non-fatal :class:`ProfileOutcome` naming the problem, same
    shape as every other failure branch here; nothing is written to disk.
    """
    needed, reason = should_install()
    if not needed:
        return skipped_outcome(reason)
    parser = parser_path()
    version = parser_version(parser) if parser else None
    if parser is None or version is None:  # pragma: no cover - should_install covers
        return ProfileOutcome(False, "AppArmor profile skipped: parser unavailable")

    resolved_exec, exec_problem = validate_exec_path(exec_path, expected_uid=expected_uid)
    if resolved_exec is None:
        return ProfileOutcome(
            False, f"AppArmor profile not installed: {exec_problem}", ok=False
        )

    attachment = service_attachment(resolved_exec, expected_uid=expected_uid)
    text = render_profile(detect_abi(), attachment)
    valid, detail = validate(parser, text)
    if not valid:
        # Refuse to install something that does not compile: loading a broken
        # profile is how you get a service that will not start.
        return ProfileOutcome(
            False, f"AppArmor profile did NOT compile, so it was not installed: {detail}", ok=False
        )
    try:
        sudo_install_file(text, PROFILE_PATH)
        sudo_run(parser, "-r", "-W", str(PROFILE_PATH))
    except Exception as exc:  # noqa: BLE001 - any failure here is non-fatal
        return ProfileOutcome(
            False,
            f"AppArmor profile could not be installed ({exc}). The gateway will "
            "still start, but the agent sandbox cannot be built on this host, so "
            "spawns will fail closed until this is resolved.",
            ok=False,
        )
    enforced, problem = verify_enforcement(sudo_capture, uid, gid)
    if not enforced:
        return ProfileOutcome(
            True,
            f"AppArmor profile written to {PROFILE_PATH} and loaded, but "
            f"enforcement was not confirmed ({problem}). Not claiming success.",
            ok=False,
        )
    return ProfileOutcome(
        True,
        f"AppArmor profile installed at {PROFILE_PATH}, attached to {attachment} "
        "— grants unprivileged userns to processes executed through the attached "
        "kirocrew launcher path (the service's ExecStart, and any launch that "
        "resolves to a file it matches), and enforcement is confirmed",
    )


def _administrator_command(parser: str, profile_path: Path, text: str) -> str:
    """The shell line that writes *text* to *profile_path* and loads it, for an administrator.

    Pasted maybe much later, it runs no file of this user, replaces no file, and leaves
    none when it fails, so that it can be pasted again.
    """
    # -r, as in install(): a profile of this name that is loaded with no file on disk
    # is an old one of ours. -a would refuse then, and leave this launcher without one.
    return (
        """sudo /bin/sh -c 'umask 022; set -C; : > "$0" || exit; printf %s "$2" >| "$0" """
        """&& "$1" -r -W "$0" || { /bin/rm "$0"; exit 1; }' """
        f"{shlex.join([str(profile_path), parser, text])}"
    )


def without_sudo_advice(exec_path: str, expected_uid: int) -> str:
    """What a user whom sudo refused is told where the profile is needed; "" if there is one."""
    ours = any(map(os.path.lexists, (PROFILE_PATH, LAUNCHER_PROFILE_PATH)))
    if ours or conflicting_attachment(Path(os.path.realpath(exec_path))):
        return ""
    head = (
        "   The AppArmor profile for this launcher is missing. Its agents cannot run in their\n"
        "   sandbox without one, under tmux too.\n"
    )
    resolved, problem = validate_exec_path(exec_path, expected_uid=expected_uid)
    if resolved is not None:
        attachment = service_attachment(resolved, expected_uid=expected_uid)
        text = _render_attached_profile(detect_abi(), PROFILE_NAME, attachment, "# By Kiro Crew\n")
        parser = parser_path() or ""
        valid, problem = validate(parser, text)
        if valid:
            return (
                f"{head}   An administrator must run this one command (copy all of it):\n\n"
                f"{_administrator_command(parser, PROFILE_PATH, text)}\n\n"
                "   After that, restart the gateway. Without a service, keep it under tmux or screen."
            )
    return f"{head}   {problem}"


def uninstall(sudo_run) -> ProfileOutcome:
    """Unload and remove the profile. Idempotent, and never raises.

    Whatever removes the service removes the profile, so a host is left exactly as
    it was found rather than carrying an orphaned grant.
    """
    if not PROFILE_PATH.exists():
        return ProfileOutcome(False, "")
    parser = parser_path()
    try:
        if parser is not None:
            # -R unloads; tolerate failure since the file removal is what matters.
            sudo_run(parser, "-R", str(PROFILE_PATH))
    except Exception:  # noqa: BLE001
        logger.warning("Could not unload the AppArmor profile", exc_info=True)
    try:
        sudo_run("rm", "-f", str(PROFILE_PATH))
    except Exception as exc:  # noqa: BLE001
        return ProfileOutcome(False, f"could not remove {PROFILE_PATH}: {exc}", ok=False)
    return ProfileOutcome(True, f"AppArmor profile removed from {PROFILE_PATH}")


# ── Direct launch (AppImage / desktop app) ────────────────────────────────────
#
# The service profile above is applied BY SYSTEMD and therefore covers exactly
# one unit. A double-clicked AppImage has no systemd in the picture: Electron
# execs the bundled backend itself, so nothing transitions it into a profile and
# the sandbox fails closed on every spawn.
#
# The transition cannot be performed from the launcher either. Entering a named
# profile needs ``aa_change_onexec``, which an ordinary unconfined user is not
# permitted to do — and ``aa-exec`` does not fail loudly when it cannot
# transition, it silently execs the command unconfined (see
# :func:`verify_enforcement`). Re-execing the backend under ``aa-exec`` would
# therefore look like it worked while changing nothing. ``sudo aa-exec`` does
# transition, but would run the gateway as root.
#
# What DOES work, and is what stock Ubuntu already does for every application in
# this position (``/etc/apparmor.d/chrome``, ``brave``, ``1password``,
# ``Discord``), is an ATTACHMENT: the profile names an executable path, and the
# kernel applies it at exec time with no privileged transition and no cooperation
# from the process. Children inherit it, which is what the backend needs.
#
# The attachment is only safe because of :func:`validate_exec_path` below. An
# attachment is a grant keyed on a path, so the path must be one that cannot be
# substituted (not world-writable) and must not be shared with unrelated programs
# (never a system interpreter). Those two rules are the whole security argument
# for this file; read them before changing anything here.

LAUNCHER_PROFILE_NAME = "kirocrew-launcher"
LAUNCHER_PROFILE_PATH = Path("/etc/apparmor.d") / LAUNCHER_PROFILE_NAME

# Directories whose contents any local user can replace. An attachment under one
# of these grants userns to whatever file appears at that path later, so it is
# refused outright. ``/tmp`` also covers an AppImage's own runtime mount
# (``/tmp/.mount_XXXXXX``), which is a fresh random path on every single launch
# and could never match twice anyway.
_UNSAFE_EXEC_PARENTS = ("/tmp/", "/var/tmp/", "/dev/shm/", "/run/", "/proc/", "/sys/")

# AppArmor treats an attachment as a glob even inside quotes, so a path
# containing one of these would silently match more than the file the user meant.
# Backslash and double quote would break out of the quoted attachment. There is
# no escaping story here worth trusting, so such a path is refused with an
# explanation instead.
_GLOB_METACHARS = '[]{}*?"\\'

# Attaching to one of these would hand unprivileged userns to every process on
# the host that runs it — the exact over-grant the service profile's docstring
# warns about for the venv interpreter symlink. Matched against the RESOLVED
# path, because that is what the kernel matches.
_SHARED_INTERPRETER_RE = re.compile(
    r"^/(?:usr/)?(?:local/)?s?bin/"
    r"(?:python[\d.]*|perl[\d.]*|ruby[\d.]*|node|bash|dash|sh|zsh|env|busybox)$"
)


def _attachment_re(profile_name: str) -> re.Pattern[str]:
    return re.compile(
        r"^profile\s+" + re.escape(profile_name) + r'\s+"(?P<path>[^"]+)"', re.MULTILINE
    )


def default_exec_path() -> str | None:
    """Path to attach to for THIS launch, or None when there is nothing to attach.

    ``$APPIMAGE`` is set by the AppImage runtime to the absolute path of the
    ``.AppImage`` file the user launched — the outer file, not the throwaway
    ``/tmp/.mount_*`` it unpacks into. That single self-contained file is exactly
    the right attachment target: it is the thing the user keeps, and it is not
    shared with any other application.

    Returning None is the correct answer for a foreground ``kirocrew gateway`` in
    a terminal: the only executable in that picture is a shared Python
    interpreter, and attaching there would over-grant to every Python process on
    the machine. That case is served by ``kirocrew service install`` instead.
    """
    value = os.environ.get("APPIMAGE", "").strip()
    return value or None


def bundled_cli() -> str:
    """This launch's CLI for the user's shell, quoted; the bare name if not found.

    The bundled launcher execs ``python -m kiro_crew``, so ``sys.argv[0]`` names
    the package's entry module there and the launcher is the file beside the
    interpreter.
    """
    from kiro_crew.sandbox import _bundled_cli_invocation  # circular import

    launcher = os.path.join(os.path.dirname(sys.executable), "kirocrew")
    beside = shlex.quote(launcher) if os.access(launcher, os.X_OK) else "kirocrew"
    return _bundled_cli_invocation() or beside


def userns_fix_command() -> str:
    """The install guide's fix for an AppArmor userns denial, for this launch.

    ``service install`` attaches its profile to the kirocrew launcher, which an
    AppImage launch never runs, and an AppImage puts no ``kirocrew`` on the
    user's PATH. So an AppImage gets its bundled CLI by absolute path and
    ``sandbox install-profile`` for the AppImage file, quoted for a shell, as the
    sandbox's own refusal text names them.
    """
    appimage = default_exec_path()
    if appimage is None:
        return "kirocrew service install"
    return f"{bundled_cli()} sandbox install-profile --path {shlex.quote(appimage)}"


def _substitutable_by_others(
    resolved: Path, expected_uid: int | None = None, *, candidate: Path | None = None
) -> str | None:
    """Explain how another local user could take over *resolved*, or None.

    The prefix denylist above is a good *message* for the common cases, but it is
    only a heuristic: a world-writable directory anywhere else — ``/srv/shared``
    at 0777, a group-writable ``/opt/apps``, a permissive network mount — would
    sail past it, and an attachment there lets any local user drop in their own
    executable and inherit the userns grant. This is the check that actually
    delivers the property the denylist only approximates.

    *candidate* is the spelling the operator gave, before resolution. The walk
    enumerates from it (:func:`kiro_crew.platform_compat.traversed_components`),
    so a symlink hop in the middle of the chain and a symlinked directory
    component's own parent are inspected along with the collapsed path's
    ancestors. Omitted, the walk starts at *resolved*, which for a symlink-free
    path is the same set of directories.

    Two rules, mirroring :func:`_resolve_trusted`'s existing test for tools this
    module hands to sudo (``st_mode & 0o022``), so the module applies one standard
    to "a path we are willing to trust":

    * **No group- or world-writable component.** Walked all the way to ``/``,
      because a writable *ancestor* is enough: rename the parent directory and the
      same absolute path now resolves to an attacker's file.
    * **Owned by the expected user.** This is the rule that makes the whole check
      sound, and it is deliberately stricter than "not owned by a stranger".
      :data:`_SHARED_INTERPRETER_RE` is a BLOCKLIST, and a blocklist of shared
      runtimes is incomplete by construction — it names python, perl, ruby, node
      and the shells, but not ``java``, ``mono``, ``dotnet``, ``php``, ``lua``,
      ``wine``, ``R`` or ``qemu-*``. Attaching to ``/usr/bin/java`` would grant
      unprivileged userns to every Java process on the host. Requiring the target
      to be owned by the expected user converts that leaky list into a complete
      invariant: a root-owned executable in a system location is, by definition,
      shared with every user of the machine.

    Stock Ubuntu's ``chrome`` and ``brave`` profiles do attach to root-owned
    binaries, which is not a contradiction — a distro packager knows the path is
    one specific application, whereas this command is handed an arbitrary
    ``--path`` and cannot know that. Packaged profiles remain the right answer for
    a system-wide install; the message says so.

    ``expected_uid`` defaults to the CALLING process's uid (the AppImage launcher
    case: an unprivileged user runs ``kirocrew sandbox install-profile`` on their
    own account). The systemd service case is different: ``kirocrew
    service install`` may itself run as root (bare root, or ``sudo``), while the
    path being attached is the venv launcher script owned by the human the
    *service* runs as (``User=`` in the unit) — a different account from whichever
    one is executing the installer. The caller passes that account's uid
    explicitly there so the check still verifies "owned by the account this grant
    is for", not "owned by whoever happens to be typing the install command".

    An administrator who deliberately runs the AppImage case as root can still
    attach to a root-owned path. That is a conscious act by someone who could edit
    ``/etc/apparmor.d`` by hand anyway; what the rule prevents is an unprivileged
    user over-granting by accident.

    A sticky bit does not rescue a world-writable directory here. Sticky only
    stops one user deleting *another's* file; it does nothing when the target does
    not exist yet, and this check must hold for the whole lifetime of the grant,
    not just the instant it is installed.
    """
    getuid = getattr(os, "getuid", None)  # absent on Windows, where this is moot
    check_uid: int | None
    if expected_uid is not None:
        check_uid = expected_uid
    elif getuid is not None:
        check_uid = getuid()
    else:
        check_uid = None
    try:
        info = resolved.stat()
    except OSError as exc:
        return f"{resolved} could not be inspected ({exc})"
    if check_uid is not None and info.st_uid != check_uid:
        owner = "root" if info.st_uid == 0 else f"uid {info.st_uid}"
        # "not by you" when the check is against the invoking process's own uid
        # (the AppImage/launcher case, expected_uid=None); "not by the expected
        # account" when a caller passed an explicit expected_uid (the systemd
        # service case) -- a message wouldn't otherwise say who "you" is
        # supposed to mean when the installer and the service run as different
        # accounts.
        whom = "you" if expected_uid is None else "the expected account"
        return (
            f"{resolved} is owned by {owner}, not by {whom} (uid "
            f"{check_uid}). An attachment grants unprivileged user namespaces to "
            "whatever runs at that path, and an executable owned by a different "
            "account is one this profile cannot vouch for: a root-owned binary in "
            "a system location is shared with every user of this machine, so "
            "attaching there would hand the grant to all of them. Point this at "
            f"{'your own' if expected_uid is None else 'the expected account'}'s "
            "copy of the app, or ship a packaged profile if you are confining a "
            "system-wide install."
        )
    # Every directory the walk from the spelling the operator gave to *resolved*
    # actually reads, plus the target — not the lexical ancestors of the collapsed
    # path, which never name a symlink hop in the middle of a chain nor a
    # symlinked directory component's own parent, and either is a directory whose
    # owner chooses what the attachment ends up granting. Closest to the target
    # first, so the message names the most specific offending component.
    walked = platform_compat.traversed_components(candidate if candidate is not None else resolved)
    if walked is None:
        return f"{resolved} could not be inspected (its path could not be walked component by component)"
    if walked[-1] != resolved:
        return f"{resolved} could not be inspected (the path resolved inconsistently)"
    writable: list[tuple[Path, os.stat_result]] = []
    for component in reversed(walked):
        try:
            info = component.stat()
        except OSError as exc:
            return f"{component} could not be inspected ({exc})"
        if info.st_mode & 0o022:
            writable.append((component, info))
        # A directory's OWNER can rename or replace entries inside it no matter
        # what the 0o022 bits say — owner-write is a different bit, and the walk
        # above only rules out group/other write. So an ancestor owned by some
        # THIRD account (not root, not the expected owner) makes the whole path
        # substitutable by that account even when every mode looks tight: they
        # rename the directory and the same absolute path resolves to their
        # file. Root-owned ancestors are trusted for the same reason the
        # root-owned system chain under / and /home is: root can already edit
        # /etc/apparmor.d directly.
        elif (
            component != resolved
            and check_uid is not None
            and info.st_uid not in (0, check_uid)
        ):
            return (
                f"the directory {component} is owned by uid {info.st_uid} — "
                "neither root nor the account this grant is for (uid "
                f"{check_uid}). A directory's owner can rename or replace what "
                f"is inside it regardless of its mode bits, so that account "
                f"could make {resolved} resolve to their own executable and "
                "inherit the unprivileged userns grant this profile carries. "
                "Move the executable under a chain owned by you and root only."
            )
    return _writable_problem(resolved, writable, check_uid, launcher=expected_uid is None)


def _writable_problem(
    resolved: Path,
    writable: list[tuple[Path, os.stat_result]],
    check_uid: int | None,
    *,
    launcher: bool,
) -> str | None:
    """Every component others can write, in one refusal with one fix; None when none.

    All at once: under umask 0002 (stock Ubuntu) both an AppImage and the folder made
    for it are group-writable, and one at a time costs a run of the command each.
    """
    if not writable:
        return None
    named = [
        f"the {'file' if path == resolved else 'directory'} {path}" for path, _info in writable
    ]
    modes = [f"(mode {info.st_mode & 0o7777:04o})" for _path, info in writable]
    more = "".join(f", and so is {name} {mode}" for name, mode in zip(named[1:], modes[1:]))
    if not launcher:  # the service case: a venv launcher
        remedy = (
            "If the venv was made under umask 002 (pip and `python -m venv` "
            "follow the umask), run `chmod -R g-w <venv>` on the venv that "
            f"holds {resolved}; otherwise tighten the permissions on "
            f"{' and '.join(str(path) for path, _info in writable)}. "
            "Then re-run `kirocrew service install`."
        )
    elif all(info.st_uid == check_uid for _path, info in writable):
        paths = shlex.join(str(path) for path, _info in writable)
        remedy = f"Run `chmod go-w {paths}`, then install the profile again."
    else:  # somebody else's shared folder: not this user's to change
        remedy = (
            "Move the AppImage under a directory only you and root can write "
            "to (for example ~/Applications)"
        )
        # A move keeps the file's own mode.
        remedy += ", then run `chmod go-w` on it there." if writable[0][0] == resolved else "."
    return (
        f"{named[0]} is group- or world-writable {modes[0]}{more}, so another local "
        f"user could put their own executable at {resolved} and inherit the "
        f"unprivileged userns grant this profile carries. {remedy}"
    )


def validate_exec_path(raw: str, expected_uid: int | None = None) -> tuple[Path | None, str]:
    """Resolve *raw* to the path AppArmor will match. ``(path, problem)``.

    On refusal returns ``(None, why)`` — every rejection is a real
    over-grant or a path that could never match, and the message names which.

    The path is RESOLVED first because AppArmor matches the path the kernel
    resolves, not the symlink that points at it. Validating before resolving is
    how a link in a safe directory pointing at ``/usr/bin/python3`` would sneak a
    host-wide grant past these checks.

    Shared by both attachment shapes: the AppImage launcher case (``exec_path``
    from ``--path`` / ``$APPIMAGE``) and the systemd service case (
    ``kirocrew_bin()``). ``expected_uid`` is forwarded to
    :func:`_substitutable_by_others` unchanged — see its docstring for why the
    service case needs an explicit override there.
    """
    if not raw or not raw.strip():
        return (None, "no executable path was given")
    candidate = Path(raw.strip())
    if not candidate.is_absolute():
        return (None, f"{candidate} is not an absolute path")
    try:
        resolved = candidate.resolve(strict=True)
    except (OSError, RuntimeError) as exc:  # RuntimeError: a symlink loop, up to Python 3.12
        return (None, f"{candidate} could not be resolved ({exc})")
    if not resolved.is_file():
        return (None, f"{resolved} is not a regular file")
    text = str(resolved)
    try:
        # The profile is a UTF-8 file, so it names the path by its UTF-8 bytes:
        # those must be the real name's. A raw byte that is not UTF-8 decodes to a
        # lone surrogate (the write would raise) or, under a non-UTF-8 filesystem
        # encoding, to another character whose UTF-8 bytes name a different file.
        utf8_ok = text.encode("utf-8") == os.fsencode(text)
    except UnicodeEncodeError:
        utf8_ok = False
    if not utf8_ok:
        name_bytes = os.fsencode(text)
        try:
            name_bytes.decode("utf-8")
        except UnicodeDecodeError:
            why = (
                "it is not valid UTF-8. Rename the file or move it to a path that is "
                "valid UTF-8."
            )
        else:
            why = (
                f"this process reads file names as {sys.getfilesystemencoding()}, not "
                "UTF-8. Run it with PYTHONUTF8=1."
            )
        return (None, f"{name_bytes!r} cannot be named in an AppArmor profile: {why}")
    for bad in _UNSAFE_EXEC_PARENTS:
        if text.startswith(bad):
            return (
                None,
                f"{resolved} lives under {bad.rstrip('/')}, which any local user can "
                "write to. An AppArmor attachment there would grant unprivileged "
                "user namespaces to whatever file later appears at that path. Move "
                "the executable somewhere durable (for example ~/Applications, or "
                "the installed venv) and re-run this command.",
            )
    if _SHARED_INTERPRETER_RE.match(text):
        return (
            None,
            f"{resolved} is a shared system interpreter. Attaching the profile "
            "there would grant unprivileged user namespaces to every program on "
            "this host that runs it. Point this at the AppImage file instead, or "
            "use `kirocrew service install`, which now attaches to the installed "
            "launcher script rather than the interpreter behind it.",
        )
    bad_chars = sorted({ch for ch in text if ch in _GLOB_METACHARS} | {
        ch for ch in text if ord(ch) < 0x20 or ord(ch) == 0x7F
    })
    if bad_chars:
        return (
            None,
            f"{resolved} contains {', '.join(repr(c) for c in bad_chars)}, which "
            "AppArmor reads as glob syntax inside an attachment. The profile would "
            "match more paths than intended, so rename the file or move it to a "
            "path without those characters.",
        )
    takeover = _substitutable_by_others(resolved, expected_uid=expected_uid, candidate=candidate)
    if takeover:
        return (None, takeover)
    return (resolved, "")


def service_attachment(resolved: Path, expected_uid: int | None = None) -> str:
    """The attachment the service profile carries for the validated launcher *resolved*.

    A launcher in one of the managed install's versioned trees
    (``<parent>/crew-venv-<version>/bin/kirocrew``) is attached as
    ``<parent>/crew-venv-*/bin/kirocrew``. Every update installs the next
    version as a sibling tree and repoints ``crew-venv-current`` at it, and the
    kernel matches the attachment against the resolved path, so one tree's
    exact path stops applying at the first fresh service start after an
    update. AppArmor's ``*`` never crosses ``/``, so the glob names the
    launcher of each sibling tree and nothing deeper.

    The glob is only as narrow as *parent*: whoever can create an entry there
    can create a matching tree. So it is used only when *parent* passes the
    takeover check :func:`validate_exec_path` applies to the launcher itself
    (:func:`_substitutable_by_others`: owned by the expected account, with no
    group- or world-writable component, nor one owned by a third account, up
    to ``/``), which leaves the grant with no account that could not already
    replace the attached launcher. A root-owned parent such as ``/srv`` under
    ``KIROCREW_VENV=/srv/crew`` fails it, since another account's
    ``/srv/crew-dev`` would match too. The glob's literal part is a prefix of
    *resolved*, which :func:`validate_exec_path` already cleared of glob
    metacharacters.

    The installer's own fixed venv (``crew-venv``) joins the glob as
    ``<parent>/crew-venv{,-*}/bin/kirocrew`` when its launcher also passes
    :func:`validate_exec_path` and resolves to ``<parent>/crew-venv/bin/kirocrew``
    beside the update trees: the installer re-run points ``crew-venv-current``
    back at that venv, and a unit installed from it starts its launcher through
    the link (``linux_unit._unit_program``). Either way the profile follows every
    tree the link can name. Otherwise the installer's venv keeps its exact
    resolved path, as does any launcher outside the layout. The layout is the
    service account's (:func:`kiro_crew.service.common.service_venv_layout`), so
    an install run under ``sudo -H`` attaches what the account's own would, except
    that it keeps the exact path when its unit cannot follow the link
    (:func:`kiro_crew.service.common.profile_follows_link`).
    """
    from kiro_crew.service import common

    exact = str(resolved)
    if resolved.name != "kirocrew" or resolved.parent.name != "bin":
        return exact
    managed = _managed_update_attachment(resolved, expected_uid)
    if managed is not None:
        return managed
    layout = common.service_venv_layout()
    stable = str(layout.stable_link / "bin" / "kirocrew")
    if not common.profile_follows_link(stable, exact, common._service_account_layout()):
        return exact
    return layout_attachment(resolved, layout, expected_uid)


def layout_attachment(
    resolved: Path, layout: ManagedVenvLayout, expected_uid: int | None = None
) -> str:
    """The widest attachment *layout* allows for *resolved*, by the ownership rules in
    :func:`service_attachment`, whichever program the unit names."""
    from kiro_crew.platform import wheel_engine

    exact = str(resolved)
    tree = resolved.parent.parent
    if resolved.name != "kirocrew" or resolved.parent.name != "bin":
        return exact
    prefix = f"{layout.legacy.name}-"
    in_installer_venv = Path(os.path.realpath(layout.legacy)) == tree
    if not in_installer_venv:
        if not tree.name.startswith(prefix):
            return exact
        try:
            versioned = layout.versioned_tree(tree.name[len(prefix) :])
            if Path(os.path.realpath(versioned)) != tree:
                return exact
        except (wheel_engine.WheelUpdateError, OSError):
            return exact
    if _substitutable_by_others(tree.parent, expected_uid=expected_uid) is not None:
        return exact
    if _installer_venv_joins(layout.legacy, tree.parent, expected_uid):
        return str(tree.parent / f"{layout.legacy.name}{_WITH_UPDATE_TREES}" / "bin" / "kirocrew")
    if in_installer_venv:
        return exact
    return str(tree.parent / f"{prefix}*" / "bin" / "kirocrew")


#: The one brace group :func:`service_attachment` renders: the installer's venv
#: and every update tree beside it (``crew-venv`` and ``crew-venv-<version>``).
_WITH_UPDATE_TREES = "{,-*}"


def _installer_venv_joins(venv: Path, parent: Path, expected_uid: int | None) -> bool:
    """May the launcher of the installer's venv *venv* share the update trees'
    attachment under *parent*?

    Only when it sits in *parent*, the directory the update trees are built in,
    unmoved by a symlink, and passes the same :func:`validate_exec_path` as
    any launcher the profile attaches to.
    """
    if Path(os.path.realpath(venv.parent)) != parent:
        return False
    launcher = venv / "bin" / "kirocrew"
    resolved, _problem = validate_exec_path(str(launcher), expected_uid=expected_uid)
    return resolved == parent / venv.name / "bin" / "kirocrew"


# A managed-update version folder: two to four dot-separated numbers.
_MANAGED_VERSION_RE = re.compile(r"[0-9]+(?:\.[0-9]+){1,3}")


def _managed_update_attachment(resolved: Path, expected_uid: int | None) -> str | None:
    """``<root>/tools/kirocrew/*/bin/kirocrew`` for a launcher in one version
    folder of a managed update (``<root>/tools/kirocrew/<version>/bin/kirocrew``),
    else ``None``.

    The service starts the shared launcher, which execs the current version's
    ``bin/kirocrew`` script (:func:`kiro_crew.service.common.service_attach_path`),
    and an update adds the next version as a sibling folder. So the profile is
    attached to that script in every version folder of THIS tool, and to no
    other tool's: the literal ``kirocrew`` folder keeps the grant off every other
    tool the same launcher dispatches. The same takeover check as the
    ``crew-venv-*`` glob applies to ``<root>/tools/kirocrew``, since whoever can
    create an entry there can create a matching folder.
    """
    version = resolved.parent.parent
    tool = version.parent
    if (
        tool.name != "kirocrew"
        or tool.parent.name != "tools"
        or not _MANAGED_VERSION_RE.fullmatch(version.name)
    ):
        return None
    if _substitutable_by_others(tool, expected_uid=expected_uid) is not None:
        return None
    return str(tool / "*" / "bin" / "kirocrew")


# How the kernel reads each wildcard in an attachment: ``*`` and ``?`` stay
# within one path component, ``**`` crosses ``/``.
_ATTACHMENT_WILDCARDS = {"**": ".*", "*": "[^/]*", "?": "[^/]"}


def attachment_covers(attachment: str, path: str) -> bool:
    """Would the kernel apply a profile attached to *attachment* when *path* is executed?

    *path* is the resolved file, the one the kernel matches. ``*``, ``?`` and
    ``**`` follow AppArmor's glob semantics, and so does the one brace group
    :func:`service_attachment` renders (``{,-*}``: nothing, or ``-`` and one
    component's worth); they are the only wildcards it renders. An attachment
    with any other glob syntax (``[``, another ``{...}``, a backslash escape) was
    written by hand and is compared as a literal string rather than guessed at,
    so it never reads as covering a path the kernel might not match. Shared by
    ``kirocrew doctor`` (:func:`service_profile_attachment`) and the update
    engine's re-attach question, so the two cannot disagree.
    """
    if attachment == path:
        return True
    head, group, tail = attachment.partition(_WITH_UPDATE_TREES)
    if any(ch in head + tail for ch in "[]{}\\"):
        return False
    pattern = _glob_pattern(head) + ("(?:-[^/]*)?" if group else "") + _glob_pattern(tail)
    return re.fullmatch(pattern, path) is not None


def _glob_pattern(glob: str) -> str:
    """*glob*'s ``*``, ``?`` and ``**`` as the kernel reads them, every other character literal."""
    return "".join(
        _ATTACHMENT_WILDCARDS.get(piece, re.escape(piece))
        for piece in re.split(r"(\*\*|\*|\?)", glob)
    )


def conflicting_attachment(resolved: Path) -> str | None:
    """Name another profile in ``/etc/apparmor.d`` already attached to *resolved*.

    A hand-written profile attached to the same AppImage is common — it is the
    workaround people find first. Two
    profiles claiming one attachment is an ambiguous load, so the caller warns.
    Best effort by design: a scan of the top-level files for a profile head that
    names the literal path, no policy parsing, and any unreadable file is skipped
    rather than failing the install.
    """
    # A profile's head alone: a comment or another profile's rule may name the path too.
    gap = r"(?:\s|#.*\n)"  # a comment may stand wherever a space may
    head = rf'^[ \t]*(?:profile{gap}+(?:(?:"[^"\n]*"|[^\s"#]+){gap}+)?)?"?'
    head += re.escape(str(resolved))
    head += rf'"?(?:{gap}+(?:\w+\s*(?:=\s*)?)?\([^)]*\))*{gap}*(?:\{{|\Z)'
    try:
        entries = sorted(LAUNCHER_PROFILE_PATH.parent.iterdir())
    except OSError:
        return None
    for entry in entries:
        try:
            if entry.name == LAUNCHER_PROFILE_NAME or not entry.is_file():
                continue
            body = entry.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        if re.search(head, body, re.MULTILINE):
            return str(entry)
    return None


def render_launcher_profile(abi: str | None, exec_path: Path) -> str:
    """Render the attached profile for a directly launched Kiro Crew.

    Same single grant and same ``flags=(unconfined)`` shape as the service
    profile — both render through :func:`_render_attached_profile`, differing
    only in name and in the prose naming which install command owns them.

    ``exec_path`` must already have passed :func:`validate_exec_path`.
    """
    comment = f"""# Managed by Kiro Crew — regenerated by `kirocrew sandbox install-profile`.
#
{_GRANT_COMMENT}# This is the profile for a DIRECTLY LAUNCHED app (AppImage/desktop), as
# opposed to the systemd service profile (/etc/apparmor.d/{PROFILE_NAME}). A
# direct launch has no systemd in the picture and a launcher cannot transition
# itself: entering a named profile needs aa_change_onexec, which an
# unprivileged unconfined process is not permitted to do. The attachment is
# applied by the kernel at exec time and inherited by the backend the app
# spawns.
#
# The attachment below is a grant keyed on a path, so `kirocrew sandbox
# install-profile` refuses to write one that points at a world-writable
# directory (/tmp and friends — including an AppImage's own /tmp/.mount_* which
# is random per launch) or at a shared interpreter such as /usr/bin/python3.
#
# It applies to THIS path only. Moving or renaming the file silently stops the
# profile from matching; `kirocrew sandbox status` reports that, and re-running
# `kirocrew sandbox install-profile` re-points it.
#
{_FLAGS_COMMENT}# Removing this file re-breaks Kiro Crew's sandbox for this app: the gateway
# will refuse to spawn the agent instead of running it without isolation.
# `kirocrew sandbox remove-profile` removes it for you.
"""
    return _render_attached_profile(abi, LAUNCHER_PROFILE_NAME, exec_path, comment)


def installed_attachment(
    profile_path: Path | None = None, profile_name: str | None = None
) -> str | None:
    """Path the installed profile at *profile_path* attaches to, or None.

    Defaults to the launcher profile (``kirocrew sandbox status``'s original
    caller). The service profile is attached too, so
    ``doctor_checks/confinement.py`` passes ``PROFILE_PATH`` / ``PROFILE_NAME`` here to answer
    the same question for the systemd service — "is the profile actually
    attached to the launcher script this host currently resolves?" — instead of
    the unit-directive check.

    Defaults are resolved INSIDE the body, not bound as parameter defaults:
    a default bound at def time would freeze in the ORIGINAL
    ``LAUNCHER_PROFILE_PATH`` object, immune to the
    ``monkeypatch.setattr(aa, "LAUNCHER_PROFILE_PATH", ...)`` this module's own
    tests rely on to avoid touching a real host's ``/etc/apparmor.d``.
    """
    if profile_path is None:
        profile_path = LAUNCHER_PROFILE_PATH
    if profile_name is None:
        profile_name = LAUNCHER_PROFILE_NAME
    try:
        # errors="replace": a profile with undecodable bytes (hand-edited,
        # corrupted) must read as "no attachment found", not crash the doctor
        # verdict with UnicodeDecodeError (which is a ValueError, so the
        # OSError guard alone would not catch it).
        body = profile_path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None
    match = _attachment_re(profile_name).search(body)
    return match.group("path") if match else None


def service_profile_attachment(
    launcher: str,
    unit_path: Path,
    profile_path: Path | None = None,
    profile_name: str | None = None,
) -> str | None:
    """The launcher the service profile really applies to today, or ``None``.

    The confining mechanism is a path attachment, not a systemd
    ``AppArmorProfile=<name>`` directive: the profile is attached BY PATH to the
    launcher script ``ExecStart`` uses, and installing the directive alongside a
    path attachment makes the directive silently win, defeating the attachment.
    So the profile applies only when its attachment clause matches the launcher
    as it resolves NOW (*launcher*, resolved strictly; :func:`attachment_covers`)
    AND the unit at *unit_path* carries no ``AppArmorProfile=`` line. Returns the
    attachment clause itself, which may be a glob. A launcher it does not match
    (a moved install, or an update under a profile attached to one tree's exact
    path) reads as ``None`` until ``kirocrew service install`` re-renders the
    profile. Shared by ``kirocrew doctor`` and the update engine's re-attach
    question.

    *profile_path*/*profile_name* default to the service profile, resolved in
    the body so a test's ``monkeypatch.setattr(apparmor, "PROFILE_PATH", ...)``
    applies.
    """
    if profile_path is None:
        profile_path = PROFILE_PATH
    if profile_name is None:
        profile_name = PROFILE_NAME
    attached = installed_attachment(profile_path, profile_name)
    if attached is None:
        return None
    try:
        current = str(Path(launcher).resolve(strict=True))
    except OSError:
        return None
    if not attachment_covers(attached, current):
        return None
    # A unit that still carries ``AppArmorProfile=`` (a hand-edited unit, a
    # drop-in, an older install) silently WINS over the path attachment. Best
    # effort: an unreadable unit (or none installed) proves nothing and does not
    # flip a verified attachment.
    try:
        # errors="replace": undecodable bytes must not crash the verdict.
        unit_text = unit_path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return attached
    if any(line.strip().startswith("AppArmorProfile=") for line in unit_text.splitlines()):
        return None
    return attached


def install_launcher(
    sudo_install_file,
    sudo_run,
    sudo_capture,
    uid: int,
    gid: int,
    exec_path: str | None = None,
) -> ProfileOutcome:
    """Attach the userns profile to a directly launched Kiro Crew. NEVER raises.

    Reuses the same host gate, parser resolution, compile check and enforcement
    probe as the service profile, so the two paths cannot drift apart in what
    they consider a supported host or a working grant.

    Re-running is the documented way to re-point the profile after the app moves,
    so this overwrites unconditionally rather than refusing when a profile is
    already installed — matching how ``service install`` re-renders its unit.
    """
    needed, reason = should_install()
    if not needed:
        return skipped_outcome(reason)

    target = exec_path or default_exec_path()
    if not target:
        return ProfileOutcome(
            False,
            "Could not tell which executable to attach the profile to: $APPIMAGE "
            "is not set, so this does not look like an AppImage launch. Pass "
            "--path with the app's executable, or run `kirocrew service install` "
            "to confine the gateway as a systemd unit instead.",
            ok=False,
        )
    resolved, problem = validate_exec_path(target)
    if resolved is None:
        return ProfileOutcome(False, f"AppArmor profile not installed: {problem}", ok=False)

    parser = parser_path()
    if parser is None:  # pragma: no cover - should_install covers this
        return ProfileOutcome(False, "AppArmor profile skipped: parser unavailable")

    text = render_launcher_profile(detect_abi(), resolved)
    valid, detail = validate(parser, text)
    if not valid:
        return ProfileOutcome(
            False,
            f"AppArmor profile did NOT compile, so it was not installed: {detail}",
            ok=False,
        )

    conflict = conflicting_attachment(resolved)
    written = False
    try:
        sudo_install_file(text, LAUNCHER_PROFILE_PATH)
        written = True
        sudo_run(parser, "-r", "-W", str(LAUNCHER_PROFILE_PATH))
    except Exception as exc:  # noqa: BLE001 - any failure here is non-fatal
        # An administrator's command replaces no file, so one that is there goes first.
        old = LAUNCHER_PROFILE_PATH if os.path.lexists(LAUNCHER_PROFILE_PATH) else conflict
        if written:
            advice = ""
        elif old:
            advice = (
                f" The AppArmor profile {old} is there already. Without sudo rights, ask an "
                "administrator to remove it if nobody needs it, then run this command again."
            )
        else:
            advice = (
                " Without sudo rights, ask an administrator to run this one command (copy "
                "all of it), then restart the app:\n\n"
                f"{_administrator_command(parser, LAUNCHER_PROFILE_PATH, text)}\n"
            )
        return ProfileOutcome(
            False,
            f"AppArmor profile could not be installed ({exc}). The app will still "
            "start, but the agent sandbox cannot be built, so spawns will fail "
            f"closed until this is resolved.{advice}",
            ok=False,
        )

    suffix = ""
    if conflict:
        suffix = (
            f" NOTE: {conflict} also appears to attach to {resolved}. Two profiles "
            "claiming one path is ambiguous — remove the older one and re-run."
        )

    enforced, why = verify_enforcement(sudo_capture, uid, gid, LAUNCHER_PROFILE_NAME)
    if not enforced:
        return ProfileOutcome(
            True,
            f"AppArmor profile written to {LAUNCHER_PROFILE_PATH} for {resolved} and "
            f"loaded, but enforcement was not confirmed ({why}). Not claiming "
            f"success.{suffix}",
            ok=False,
        )
    return ProfileOutcome(
        True,
        f"AppArmor profile installed at {LAUNCHER_PROFILE_PATH} — grants "
        f"unprivileged userns to {resolved} only, and enforcement is confirmed. "
        "Restart the app so the kernel applies it at exec time."
        + suffix,
    )


def uninstall_launcher(sudo_run) -> ProfileOutcome:
    """Unload and remove the launcher profile. Idempotent, and never raises."""
    if not LAUNCHER_PROFILE_PATH.exists():
        return ProfileOutcome(False, "")
    parser = parser_path()
    try:
        if parser is not None:
            sudo_run(parser, "-R", str(LAUNCHER_PROFILE_PATH))
    except Exception:  # noqa: BLE001
        logger.warning("Could not unload the launcher AppArmor profile", exc_info=True)
    try:
        sudo_run("rm", "-f", str(LAUNCHER_PROFILE_PATH))
    except Exception as exc:  # noqa: BLE001
        return ProfileOutcome(
            False, f"could not remove {LAUNCHER_PROFILE_PATH}: {exc}", ok=False
        )
    return ProfileOutcome(True, f"AppArmor profile removed from {LAUNCHER_PROFILE_PATH}")


def _parser_blocker() -> str:
    """``should_install``'s reason, read only when status is about to give advice.

    The parser check runs a subprocess, so a covered launch never pays for it.
    """
    return should_install()[1]


def launcher_status(exec_path: str | None = None) -> tuple[bool, str]:
    """Whether the current launch is covered by the launcher profile, plus detail.

    Reports a STALE attachment as its own case, because a moved or renamed
    AppImage silently stops matching. The kernel gives no error for that — the
    profile simply never applies — so a status that only checked for the file's
    existence would report a working setup while the sandbox stayed broken.
    """
    if not apparmor_is_active() or not userns_restricted():
        return (True, "this host does not restrict unprivileged user namespaces")
    attached = installed_attachment()
    target = exec_path or default_exec_path()
    if attached is None:
        if not target:
            # The service profile needs the same parser, so name it first.
            first = (
                f"The AppArmor profile cannot be installed yet: {blocked}. "
                "Install or upgrade the apparmor package (apparmor_parser 4.x or newer) first. "
                if isinstance(blocked := _parser_blocker(), BlockedReason)
                else ""
            )
            return (
                False,
                "no launcher profile is installed, and $APPIMAGE is not set so this "
                f"is not an AppImage launch. {first}Use `kirocrew service install` to "
                "confine the gateway as a systemd unit.",
            )
        if isinstance(blocked := _parser_blocker(), BlockedReason):
            return (
                False,
                f"no launcher profile can be installed: {blocked}. {_STATUS_REMEDY}",
            )
        return (
            False,
            f"no launcher profile is installed, so {target} runs unconfined and the "
            "agent sandbox cannot be built. Run `kirocrew sandbox install-profile`.",
        )
    if not target:
        # A terminal names no app, so the attached file is all there is to check.
        try:
            stale = os.path.realpath(attached, strict=True) != attached
        except (OSError, ValueError) as exc:
            # Gone, or a link to itself. A path that cannot be looked at speaks for nothing:
            # one in a folder without rights, or a damaged one (ValueError: a NUL byte).
            gone = (errno.ENOENT, errno.ENOTDIR, errno.ELOOP)
            stale = isinstance(exc, OSError) and exc.errno in gone
        if stale:
            return (
                False,
                f"the installed launcher profile attaches to {attached}, but the app is no "
                f"longer there, so the profile does not apply. Run `{bundled_cli()} sandbox "
                "install-profile --path` with the app's file to re-point it.",
            )
        return (
            True,
            f"launcher profile is installed and attached to {attached}. It covers no other "
            "file: check one with --path.",
        )
    resolved, problem = validate_exec_path(target)
    current = str(resolved) if resolved is not None else target
    if attached != current:
        if isinstance(blocked := _parser_blocker(), BlockedReason):
            return (
                False,
                f"the installed launcher profile attaches to {attached}, but this app is "
                f"running from {current}, so the profile does not apply"
                + (f" ({problem})" if problem else "")
                + f", and a new one cannot be installed: {blocked}. {_STATUS_REMEDY}",
            )
        return (
            False,
            f"the installed launcher profile attaches to {attached}, but this app "
            f"is running from {current}, so the profile does not apply"
            + (f" ({problem})" if problem else "")
            + ". Re-run `kirocrew sandbox install-profile` to re-point it.",
        )
    return (True, f"launcher profile is installed and attached to {current}")
