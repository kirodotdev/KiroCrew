"""Which macOS apps cannot take a click delivered at a point in the background.

``app_post`` posts a located mouse event to the target's pid and ``sky_click`` routes
one to its window, and neither moves the real pointer. Three toolkits do not take such
a click: Tk reads where the real pointer is and acts there, LibreOffice's VCL drops the
event, and GDK's Quartz backend (GTK 2 and GTK 3) brings its window to the front
instead of taking the press. Each time the result said the click was sent.

So before either route sends a point, the macOS driver asks :func:`pointer_toolkit`
which of them the target has loaded, and refuses by name with nothing sent
(:func:`refusal`). The answer comes from the files the process has mapped, read with
``proc_pidinfo(PROC_PIDREGIONPATHINFO)`` through ``platform_compat``'s shared
``libproc`` handle: a same-user read that needs no task port and no entitlement. A
toolkit is matched by the base name of a mapped file (:data:`TOOLKIT_FILES`), or by a
path segment for a framework bundle (:data:`TOOLKIT_FRAMEWORKS`).

The read is bounded by :data:`MAX_REGIONS` regions and :data:`READ_BUDGET_SECS` on an
injected clock, and stops at the first match. It never raises: a process it cannot
read, or a walk it cannot finish, answers ``None`` and keeps today's route, as does a
toolkit that is loaded only from the shared system cache (it maps no file of its own).
Element actions are never asked, because they send no point.
"""

from __future__ import annotations

import ctypes
import logging
import time
from typing import Any, Callable

from kiro_crew import platform_compat

logger = logging.getLogger(__name__)

#: ``proc_pidinfo`` flavor that fills one ``proc_regionwithpathinfo`` for the region at
#: or after the address passed.
PROC_PIDREGIONPATHINFO = 8
#: ``sizeof(struct proc_regionwithpathinfo)``: a 96-byte ``proc_regioninfo``, then a
#: ``vnode_info_path`` (a 152-byte ``vnode_info`` and a ``MAXPATHLEN`` path). The kernel
#: answers with the bytes it filled, so any other count means the layout did not hold.
REGION_WITH_PATH_SIZE = 1272
#: ``pri_address`` and ``pri_size``, the two ``uint64_t`` that end ``proc_regioninfo``.
_PRI_ADDRESS_OFFSET = 80
_PRI_SIZE_OFFSET = 88
_REGION_INFO_SIZE = 96
#: ``prp_vip.vip_path``: the region info, then the 152-byte ``vnode_info``.
_VIP_PATH_OFFSET = _REGION_INFO_SIZE + 152

#: A walk stops after this many regions, which a GUI app does not reach.
MAX_REGIONS = 50_000
#: And after this long, measured on the injected clock.
READ_BUDGET_SECS = 0.25

TOOLKIT_TK = "Tk"
TOOLKIT_VCL = "LibreOffice's VCL"
TOOLKIT_GDK = "GTK on the Quartz backend"

#: Base-name prefixes of the mapped files that mark each toolkit: Tk 8 (``libtk8.6``),
#: Tk 9 (``libtcl9tk9.0``), Python's ``_tkinter`` extension, LibreOffice's macOS VCL
#: plug-in, GTK 3's GDK and GTK 2's Quartz GDK.
TOOLKIT_FILES: "tuple[tuple[str, str], ...]" = (
    ("libtk8", TOOLKIT_TK),
    ("libtcl9tk", TOOLKIT_TK),
    ("_tkinter.", TOOLKIT_TK),
    ("libvclplug_osx", TOOLKIT_VCL),
    ("libgdk-3.", TOOLKIT_GDK),
    ("libgdk-quartz-", TOOLKIT_GDK),
)
#: Framework bundles that mark a toolkit wherever they are installed.
TOOLKIT_FRAMEWORKS: "tuple[tuple[str, str], ...]" = (("/Tk.framework/", TOOLKIT_TK),)

ERR_POINTER_TOOLKIT = (
    "'{app}' is built with {toolkit}, which does not take a click_method '{method}' "
    "{gesture} at a point: it acts where the real pointer is, drops the event, or brings "
    "its window to the front instead. Nothing was sent; address the control by "
    "element_index, or name click_method 'global' to move the real pointer there"
)


def _libproc() -> Any:
    """The shared ``libproc`` handle, ``proc_pidinfo`` bound, or ``None`` off macOS."""
    return platform_compat._darwin_libproc_handle()


def toolkit_of(path: str) -> "str | None":
    """The toolkit a mapped file at *path* marks, or ``None``."""
    base = path.rsplit("/", 1)[-1]
    for prefix, toolkit in TOOLKIT_FILES:
        if base.startswith(prefix):
            return toolkit
    for segment, toolkit in TOOLKIT_FRAMEWORKS:
        if segment in path:
            return toolkit
    return None


def pointer_toolkit(pid: int, *, clock: Callable[[], float] = time.monotonic) -> "str | None":
    """The pointer-reading toolkit *pid* has loaded, or ``None``. Never raises.

    ``None`` also answers a process that cannot be read and a walk cut by
    :data:`MAX_REGIONS` or :data:`READ_BUDGET_SECS`, so those keep today's route.
    """
    try:
        lib = _libproc()
        if lib is None:
            return None
        buf = ctypes.create_string_buffer(REGION_WITH_PATH_SIZE)
        deadline = clock() + READ_BUDGET_SECS
        address = 0
        for _ in range(MAX_REGIONS):
            if clock() > deadline:
                return None
            filled = lib.proc_pidinfo(
                int(pid), PROC_PIDREGIONPATHINFO, address, buf, REGION_WITH_PATH_SIZE
            )
            if filled != REGION_WITH_PATH_SIZE:
                # 0 past the last region; any other count is an error or a layout
                # this module does not know.
                return None
            raw = buf.raw
            path = raw[_VIP_PATH_OFFSET:REGION_WITH_PATH_SIZE].split(b"\0", 1)[0]
            if path:
                toolkit = toolkit_of(path.decode("utf-8", errors="replace"))
                if toolkit is not None:
                    return toolkit
            start = int.from_bytes(raw[_PRI_ADDRESS_OFFSET:_PRI_SIZE_OFFSET], "little")
            size = int.from_bytes(raw[_PRI_SIZE_OFFSET:_REGION_INFO_SIZE], "little")
            following = start + size
            if following <= address:
                return None
            address = following
    except Exception:
        logger.debug("mapped-file read failed for pid %s", pid, exc_info=True)
    return None


def refusal(app_name: str, pid: int, method: str, gesture: str) -> "str | None":
    """The refusal for a *gesture* at a point through *method*, or ``None`` to send it."""
    toolkit = pointer_toolkit(pid)
    if toolkit is None:
        return None
    return ERR_POINTER_TOOLKIT.format(app=app_name, toolkit=toolkit, method=method, gesture=gesture)


__all__ = [
    "ERR_POINTER_TOOLKIT",
    "MAX_REGIONS",
    "PROC_PIDREGIONPATHINFO",
    "READ_BUDGET_SECS",
    "REGION_WITH_PATH_SIZE",
    "TOOLKIT_FILES",
    "TOOLKIT_FRAMEWORKS",
    "TOOLKIT_GDK",
    "TOOLKIT_TK",
    "TOOLKIT_VCL",
    "pointer_toolkit",
    "refusal",
    "toolkit_of",
]
