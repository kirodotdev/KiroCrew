"""What an app entry is matched against, and the per-call check that vouches for it.

An operator's ``allowed_apps`` entry is a NAME, and a name alone says nothing about which
program on disk produced a window: any program saved under that file name, in any folder,
carries it. So a platform that can read where a window's program came from marks the
:class:`~kiro_crew.computer_use.types.AppRef` with an ANCHOR kind, and an entry that
matches by name is honoured only when the driver also vouches for that anchor.

This module is the platform-free half: the anchor kinds, the names an anchored ref may
be matched by, the reasons a check refuses with when no platform answer exists, and the
per-call wrapper that memoizes the driver's answers and turns any failure into a
refusal. The Windows answer lives in :mod:`windows_program_identity`.

:mod:`types` holds the two kinds it builds itself (:data:`ANCHOR_UNSET`, the default of
every ref, and :data:`ANCHOR_LAUNCH_TARGET`); they are re-exported here beside the rest.
"""

from __future__ import annotations

import logging
from typing import Callable

from kiro_crew.computer_use.types import ANCHOR_LAUNCH_TARGET, ANCHOR_UNSET, AppRef

logger = logging.getLogger(__name__)

#: An ordinary Windows window, named by the program file the kernel reports for its
#: process. Set even when that path could not be read, so an allowed-apps entry is then
#: refused rather than matched by a name.
ANCHOR_IMAGE_PATH = "image_path"
#: A Windows window fronted by the system window host, named by its title.
ANCHOR_HOST_TITLE = "host_title"

#: The remedy every allowed-apps refusal can name: the deny list needs no identity check.
EMPTY_LIST_REMEDY = "empty allowed_apps and block apps with extra_denied_apps instead"
REASON_UNCHECKED = (
    "it matches an allowed-apps entry by name, but its identity could not be checked, so "
    "the entry does not cover it. Try again, or " + EMPTY_LIST_REMEDY
)
REASON_DRIVER_CANNOT_CHECK = (
    "it matches an allowed-apps entry by name, but this driver cannot check an app's "
    "program file, so the entry does not cover it. To use this driver, " + EMPTY_LIST_REMEDY
)
REASON_DOWNLOADED_DRIVER = (
    "the downloaded driver reports app names only, and on Windows an allowed-apps entry "
    "needs the program file the built-in driver reads. Use the built-in driver, or "
    + EMPTY_LIST_REMEDY
)

#: Answers "may this ref satisfy the allowed-apps list": ``None`` yes, else the reason.
AnchorVerifier = Callable[[AppRef], "str | None"]

_EXE_SUFFIX = ".exe"


def program_file_name(image_path: str) -> str:
    """The last component of a Windows *image_path*, lowercased, or ``""``.

    Splits on both separators by hand rather than through ``os.path``, so the answer is
    the same on a test host whose separator is ``/``.
    """
    return image_path.replace("/", "\\").rsplit("\\", 1)[-1].strip().lower()


def anchored_names(image_path: str) -> tuple[str, str]:
    """``(file name, stem)`` an anchored ref may be matched by: ``msedge.exe``, ``msedge``."""
    name = program_file_name(image_path)
    stem = name[: -len(_EXE_SUFFIX)] if name.endswith(_EXE_SUFFIX) else name
    return name, stem


def checked(verify: AnchorVerifier, app: AppRef) -> "str | None":
    """*verify*'s answer for *app*, with every failure turned into a refusal.

    Only ``None`` allows. An exception, or an answer that is neither ``None`` nor a
    non-empty string, refuses with :data:`REASON_UNCHECKED`, because a check that did
    not answer has not vouched for anything.
    """
    try:
        answer = verify(app)
    except Exception:  # noqa: BLE001 - a failed check refuses; it must not fail the call
        logger.debug("computer-use: the app identity check failed", exc_info=True)
        return REASON_UNCHECKED
    if answer is None:
        return None
    if isinstance(answer, str) and answer:
        return answer
    return REASON_UNCHECKED


def dispatch_verifier(verify: AnchorVerifier) -> AnchorVerifier:
    """One call's verifier: *verify* behind :func:`checked`, memoized per program file.

    A ref that carries a program file is keyed by ``(anchor, image path)``, exactly as
    spelled, so a listing with many windows of one program asks the driver once. The
    path is not folded: a fold wider than the file system's own would let two different
    files share one answer, and a resolved path has one spelling anyway. A ref with no
    program file is asked every time, because nothing but the ref itself says what its
    answer depends on. The memo lives only as long as the returned function, which the
    dispatcher builds once per tool call: nothing is cached across calls, so a program
    file that changes between two calls is judged again.
    """
    answers: dict[tuple[str, str], "str | None"] = {}

    def verifier(app: AppRef) -> "str | None":
        if not app.image_path:
            return checked(verify, app)
        key = (app.anchor, app.image_path)
        if key not in answers:
            answers[key] = checked(verify, app)
        return answers[key]

    return verifier


__all__ = [
    "ANCHOR_HOST_TITLE",
    "ANCHOR_IMAGE_PATH",
    "ANCHOR_LAUNCH_TARGET",
    "ANCHOR_UNSET",
    "AnchorVerifier",
    "EMPTY_LIST_REMEDY",
    "REASON_DOWNLOADED_DRIVER",
    "REASON_DRIVER_CANNOT_CHECK",
    "REASON_UNCHECKED",
    "anchored_names",
    "checked",
    "dispatch_verifier",
    "program_file_name",
]
