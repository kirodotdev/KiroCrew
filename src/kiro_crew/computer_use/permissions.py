"""macOS TCC permission probing: **a hint, never a gate**.

This module puts a helpful hint in the Settings panel and the doctor. No answer of
it decides whether an action proceeds, and no caller may treat its ``missing`` as
"unavailable". The measured case (#644, native driver): ``kirocrew computer doctor
--json``, which reads in a process of its own, reported **both** grants ``missing``
while a full-fidelity window capture and a complete accessibility tree came back.

One gate reads the same macOS answer without this module: ``capture_macos`` asks
``CGPreflightScreenCaptureAccess`` in the process that captures, and takes no picture
while that is not a yes, since the capture would make macOS ask the person for the
grant and only their own click on a setup step may do that. The case above was read by
the doctor, not by the process that captures. Should this reading be wrong too, the
agent works from the tree and is told so, and the owner's Run check still captures.

The reason a reading can be wrong is how macOS attributes a TCC grant. The grant
follows the process macOS holds **responsible** for the one that asks, not the program
that asks, and so does each reading here: it answers for the responsible process of
the process that reads.
The gateway does every accessibility read and capture itself, so the grant belongs to
whatever launched it: the desktop app when packaged, the terminal for a dev
``kirocrew gateway``, an IDE if launched from one. ``kirocrew computer doctor`` reads in
its own process, so run from another terminal it reports that terminal's grants, and
``missing`` for a gateway that is fully authorized. :func:`responsible_app` names the
app the user should actually grant, because "grant Accessibility to Kiro Crew" is
unactionable advice when the thing holding the grant is their terminal.

A reading here never prompts: as its process's first trust check it shows nothing and
lists the app in System Settings > Accessibility, switched off.

The send gate (``macos_ffi_ax.accessibility_trusted``) never reads this module: it reads
``AXIsProcessTrusted()`` in the process that sends and, on a false, in a child running
the same interpreter, which keeps that process's responsible process.

It reads macOS's own responsibility record rather than guessing from the process
tree. A parent walk was measured wrong: a non-root caller cannot read the full BSD
info of the root ``login`` every terminal tab runs under, so the walk stopped there
and named the Python interpreter. It is also blind to tmux, the launch agent and
trees whose starting app quit, which the record answers for.

Two related hazards this module is careful about:

* ``CGRequestScreenCaptureAccess`` is **never** called and is not even bound in
  :mod:`macos_ffi`. It pops a system dialog from the calling process, which from a
  background sidecar is an unexplained prompt the operator cannot attribute to
  anything they did. Only the ``Preflight`` variant is used.
* Ad-hoc re-signing anything in the process chain **voids an existing grant**
  (observed permanently breaking Accessibility 3/3 times on a re-signed bundle).
  ``packaging/resign-macos-libs.sh`` re-signs native libs, so a user whose
  permissions "worked yesterday" may have been broken by an update rather than by
  a setting.
"""

from __future__ import annotations

import logging
from pathlib import PurePosixPath

from kiro_crew import platform_compat
from kiro_crew.computer_use import macos_ffi
from kiro_crew.computer_use.responsible import (
    KIND_OTHER_APP,
    KIND_PROGRAM,
    KIND_SELF,
    KIND_TERMINAL,
    KIND_THIS_APP,
    KIND_UNKNOWN,
    ResponsibleApp,
    clean_name,
)
from kiro_crew.computer_use.types import (
    PERMISSION_GRANTED,
    PERMISSION_MISSING,
    PERMISSION_UNKNOWN,
    PERMISSION_UNSUPPORTED,
    PermissionProbe,
)

logger = logging.getLogger(__name__)

# Payload keys, so the handler, the CLI and the frontend share one spelling.
KEY_ACCESSIBILITY = "accessibility"
KEY_SCREEN_RECORDING = "screen_recording"
KEY_RESPONSIBLE_HINT = "responsible_hint"

#: :func:`holder_identity`'s kind for a holder that is an app's main executable. Not a
#: wire kind: which app it is (the desktop app, a terminal, another app) only chooses
#: words, and the bundle's path already says which app holds the grants.
HOLDER_APP = "app"

#: ``Foo.app/Contents/MacOS/Foo``: the two directories between a bundle and its main
#: executable.
_BUNDLE_EXECUTABLE_DIRS = ("Contents", "MacOS")
_APP_SUFFIX = ".app"


def probe() -> PermissionProbe:
    """Probe the two TCC grants. ADVISORY. Never raises.

    Returns :data:`PERMISSION_UNSUPPORTED` off macOS, :data:`PERMISSION_UNKNOWN`
    when the frameworks cannot be loaded or a probe call fails, and otherwise
    ``granted``/``missing`` — with the standing caveat that ``missing`` is not
    authoritative.
    """
    if not platform_compat.IS_MACOS:
        return PermissionProbe(
            accessibility=PERMISSION_UNSUPPORTED, screen_recording=PERMISSION_UNSUPPORTED
        )
    try:
        accessibility = (
            PERMISSION_GRANTED if macos_ffi.ax_is_process_trusted() else PERMISSION_MISSING
        )
    except Exception:
        logger.debug("AXIsProcessTrusted probe failed", exc_info=True)
        accessibility = PERMISSION_UNKNOWN
    try:
        screen = PERMISSION_GRANTED if macos_ffi.preflight_screen_capture() else PERMISSION_MISSING
    except Exception:
        logger.debug("CGPreflightScreenCaptureAccess probe failed", exc_info=True)
        screen = PERMISSION_UNKNOWN
    return PermissionProbe(accessibility=accessibility, screen_recording=screen)


def probe_dict() -> dict[str, str]:
    """The probe as a plain, JSON-safe dict.

    A separate function rather than ``dataclasses.asdict`` so the wire key names
    are stated once, here, and cannot drift when a field is renamed.
    """
    result = probe()
    return {
        KEY_ACCESSIBILITY: result.accessibility,
        KEY_SCREEN_RECORDING: result.screen_recording,
    }


def responsible_app(subject_pid: int) -> ResponsibleApp:
    """The app macOS holds responsible for *subject_pid*'s grants. ADVISORY. Never raises.

    The probe child passes its parent, the gateway; the doctor passes the running
    gateway, or itself when none runs. Rules, in order, over macOS's responsibility
    record, executable paths, and a process's parent and flags (no file is read):

    * no record: ``unknown``;
    * the record names the subject itself: ``self``, unnamed. No app holds the
      grants then, and the subject's live parent, when there is one, is a program
      such as the Python that started it, which nobody can quit and reopen;
    * the holder is not an app's main executable: ``program``, named by file name;
    * the holder is the subject's parent and the subject's program lies inside the
      holder's app: ``this_app``;
    * some process the holder is responsible for has a controlling terminal:
      ``terminal``;
    * otherwise ``other_app``, with ``app_started_gateway`` when the subject's parent is
      the main executable of the app the subject's program lies in.

    An app is named by its bundle's file name without ``.app``. Off macOS, and on any
    failure, the answer is ``unknown``: a wrong name sends a user to the wrong switch.
    """
    if not platform_compat.IS_MACOS or subject_pid <= 0:
        return ResponsibleApp()
    try:
        return _responsible_app(subject_pid)
    except Exception:
        logger.debug("responsible app lookup failed", exc_info=True)
        return ResponsibleApp()


def holder_identity(subject_pid: int) -> tuple[str, str]:
    """Who holds *subject_pid*'s grants, as ``(kind, path)``: what a desktop check is
    recorded for. Never raises.

    The record and the first rules of :func:`responsible_app`, without the reads that
    only choose its words (the subject's parent, the pass over the process table), so a
    setup status read pays two libproc reads for it:

    * ``("self", "")``: the record names the subject itself;
    * ``("app", <the bundle's path>)``: the holder is an app's main executable;
    * ``("program", <its executable's path>)``: the holder is any other program;
    * ``("unknown", "")``: no record, the holder's program could not be read, off macOS,
      or any failure. It is its own value, so it never equals a named holder or ``self``.
    """
    if not platform_compat.IS_MACOS or subject_pid <= 0:
        return KIND_UNKNOWN, ""
    try:
        holder, image = _read_holder(subject_pid)
    except Exception:
        logger.debug("responsible holder lookup failed", exc_info=True)
        return KIND_UNKNOWN, ""
    if holder == subject_pid:
        return KIND_SELF, ""
    if not image:
        return KIND_UNKNOWN, ""
    bundle = _main_executable_bundle(image)
    return (HOLDER_APP, str(bundle)) if bundle is not None else (KIND_PROGRAM, image)


def _read_holder(subject: int) -> tuple[int, str]:
    """macOS's record for *subject*: the holder's pid, and its program's path.

    The path is ``""`` when the record names no holder, names the subject itself, or the
    holder's program cannot be read.
    """
    holder = macos_ffi.responsible_pid(subject)
    if holder <= 0 or holder == subject:
        return holder, ""
    return holder, macos_ffi.executable_path(holder)


def _responsible_app(subject: int) -> ResponsibleApp:
    holder, image = _read_holder(subject)
    if holder == subject:
        return ResponsibleApp(kind=KIND_SELF)
    if not image:
        return ResponsibleApp()
    bundle = _main_executable_bundle(image)
    if bundle is None:
        return ResponsibleApp(kind=KIND_PROGRAM, name=clean_name(PurePosixPath(image).name))
    name = _bundle_name(bundle)
    facts = macos_ffi.process_parent_and_flags(subject)
    parent = facts[0] if facts is not None else -1
    program = macos_ffi.executable_path(subject)
    if holder == parent and _lies_inside(program, bundle):
        return ResponsibleApp(kind=KIND_THIS_APP, name=name)
    if _holds_a_terminal(holder):
        return ResponsibleApp(kind=KIND_TERMINAL, name=name)
    return ResponsibleApp(
        kind=KIND_OTHER_APP, name=name, app_started_gateway=_started_by_its_app(program, parent)
    )


def _started_by_its_app(program: str, parent: int) -> bool:
    """Whether *parent* is the main executable of the app *program* lies in.

    A parent running the same executable is not that app: a framework Python runs from
    a ``Python.app``, and one that starts another is no desktop app anyone can quit.
    """
    if parent <= 0 or not program:
        return False
    image = macos_ffi.executable_path(parent)
    bundle = _main_executable_bundle(image) if image and image != program else None
    return bundle is not None and _lies_inside(program, bundle)


def _main_executable_bundle(image: str) -> PurePosixPath | None:
    """The ``.app`` whose main executable *image* is, or ``None``.

    The path shape alone, ``Foo.app/Contents/MacOS/<file>``: a helper binary deeper in
    a bundle is not the app the record names, and nothing on disk is read.
    """
    path = PurePosixPath(image)
    if not path.is_absolute() or len(path.parts) < 5:
        return None
    contents, macos_dir = path.parts[-3], path.parts[-2]
    bundle = path.parent.parent.parent
    if (contents, macos_dir) != _BUNDLE_EXECUTABLE_DIRS or not _is_app_name(bundle.name):
        return None
    return bundle


def _lies_inside(image: str, bundle: PurePosixPath) -> bool:
    return PurePosixPath(image).is_relative_to(bundle)


def _is_app_name(name: str) -> bool:
    return name.endswith(_APP_SUFFIX) and len(name) > len(_APP_SUFFIX)


def _bundle_name(bundle: PurePosixPath) -> str:
    return clean_name(bundle.name[: -len(_APP_SUFFIX)])


def _holds_a_terminal(holder: int) -> bool:
    """Whether a process *holder* is responsible for has a controlling terminal.

    Keyed to the holder, not to the gateway's own terminal, so the answer survives a
    restart that starts the gateway in a new session. One pass over the process table,
    which :func:`macos_ffi.all_pids` caps; the record is read only for the processes
    with a terminal.
    """
    for pid in macos_ffi.all_pids():
        if pid == holder:
            continue
        facts = macos_ffi.process_parent_and_flags(pid)
        if facts is None or not facts[1] & macos_ffi.PROC_FLAG_CONTROLT:
            continue
        if macos_ffi.responsible_pid(pid) == holder:
            return True
    return False


__all__ = [
    "HOLDER_APP",
    "KEY_ACCESSIBILITY",
    "KEY_RESPONSIBLE_HINT",
    "KEY_SCREEN_RECORDING",
    "holder_identity",
    "probe",
    "probe_dict",
    "responsible_app",
]
