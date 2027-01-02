"""Whether a running macOS program carries the code signature of a given one.

A name or a path does not show which program a process runs, and a browser that stays open over
its own update is at neither any more: Chrome runs on from a copy of itself whose folder ends in
``.app.bundle``, which it makes at each start so that this very question still has an answer
(Chromium's ``code_sign_clone_manager.h``). So the system is asked of the process itself.
"""

from __future__ import annotations

import ctypes
import functools
from ctypes import c_char_p, c_int32, c_long, c_uint32, c_void_p
from typing import Any

_FRAMEWORK = "/System/Library/Frameworks/{0}.framework/{0}"
_UTF8 = 0x08000100  # kCFStringEncodingUTF8
_INT32 = 3  # kCFNumberSInt32Type
#: What ``SecCodeCheckValidity`` says of a program that is signed by nobody or by somebody else.
_UNSIGNED, _OTHER = -67062, -67050  # errSecCSUnsigned, errSecCSReqFailed


def runs_as(pid: int, requirement: str) -> bool | None:
    """Whether process *pid* meets the code *requirement* (Apple's requirement language), or
    ``None`` where the system cannot tell. BLOCKING, for some milliseconds."""
    cf, security = _frameworks()
    made: list[Any] = []
    try:
        number = c_int32(pid)
        made.append(cf.CFNumberCreate(None, _INT32, ctypes.byref(number)))
        made.append(cf.CFStringCreateWithCString(None, requirement.encode(), _UTF8))
        if not all(made):
            return None
        keys = (c_void_p * 1)(c_void_p.in_dll(security, "kSecGuestAttributePid"))
        values = (c_void_p * 1)(made[0])
        calls = [
            ctypes.addressof(ctypes.c_char.in_dll(cf, f"kCFTypeDictionary{part}CallBacks"))
            for part in ("Key", "Value")
        ]
        about = cf.CFDictionaryCreate(None, keys, values, 1, *calls)
        if not about:
            return None
        made.append(about)
        code, rule = c_void_p(), c_void_p()
        if security.SecRequirementCreateWithString(made[1], 0, ctypes.byref(rule)):
            return None
        made.append(rule)
        if security.SecCodeCopyGuestWithAttributes(None, about, 0, ctypes.byref(code)):
            return None
        made.append(code)
        said = security.SecCodeCheckValidity(code, 0, rule)
        return {0: True, _UNSIGNED: False, _OTHER: False}.get(said)
    finally:
        for thing in made:
            if thing:
                cf.CFRelease(thing)


@functools.lru_cache(maxsize=1)
def _frameworks() -> tuple[Any, Any]:
    cf = ctypes.CDLL(_FRAMEWORK.format("CoreFoundation"))
    security = ctypes.CDLL(_FRAMEWORK.format("Security"))
    for library, name, result, takes in (
        (cf, "CFNumberCreate", c_void_p, [c_void_p, c_long, c_void_p]),
        (cf, "CFStringCreateWithCString", c_void_p, [c_void_p, c_char_p, c_uint32]),
        (cf, "CFDictionaryCreate", c_void_p, [c_void_p] * 3 + [c_long] + [c_void_p] * 2),
        (cf, "CFRelease", None, [c_void_p]),
        (security, "SecRequirementCreateWithString", c_int32, [c_void_p, c_uint32, c_void_p]),
        (
            security,
            "SecCodeCopyGuestWithAttributes",
            c_int32,
            [c_void_p] * 2 + [c_uint32, c_void_p],
        ),
        (security, "SecCodeCheckValidity", c_int32, [c_void_p, c_uint32, c_void_p]),
    ):
        call = getattr(library, name)
        call.restype, call.argtypes = result, takes
    return cf, security


__all__ = ["runs_as"]
