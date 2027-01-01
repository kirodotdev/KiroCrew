"""Simplified characters for Chinese that the recognizer wrote in Traditional ones.

Whisper has one language for Chinese and no setting for its script: for a voice from mainland China
it writes most sentences in Traditional characters. macOS and Windows can write such a text in
Simplified ones, and the words stay the same. Linux has nothing for it in the system, so there the
text stays as the recognizer wrote it.
"""

from __future__ import annotations

import ctypes
import logging

from kiro_crew.platform_compat import IS_MACOS, IS_WINDOWS
from kiro_crew.voice_reply_language import system_languages

logger = logging.getLogger(__name__)

_CF_PATH = "/System/Library/Frameworks/CoreFoundation.framework/CoreFoundation"
_UTF8 = 0x08000100  # kCFStringEncodingUTF8
_LCMAP_SIMPLIFIED_CHINESE = 0x02000000

#: GB2312 has these too, but a Simplified text writes another one: 以後 is 以后.
_ONLY_TRADITIONAL = "後徵夥麽菸摺"
#: 關於 is 关于 and 餅乾 is 饼干, but the names 於先生 and 乾隆 are the same in both scripts. So these
#: two are written over in a Traditional text, and do not tell that a text is one.
_ALSO_TRADITIONAL = _ONLY_TRADITIONAL + "乾於"
#: Windows leaves some of these, so there each is always the same one. macOS reads the word.
_ON_WINDOWS = str.maketrans(_ALSO_TRADITIONAL, "后征伙么烟折干于")
#: Another one in 看著 and 甚麼, the same one in 著名 and 甚至. macOS tells them apart by the word.
_BY_THE_WORD = "著甚"


def for_the_person(texts: list[str]) -> list[str]:
    """BLOCKING. *texts* in Simplified characters. As they are when the person has Traditional
    Chinese anywhere (for speech, for replies, for the app, in the system), or when any of it fails.
    """
    try:
        if not (IS_MACOS or IS_WINDOWS) or _reads_traditional():
            return texts
        return [_simplified(text) for text in texts]
    except Exception:
        logger.debug("Chinese text stays as the recognizer wrote it", exc_info=True)
        return texts


def _simplified(text: str) -> str:
    """The system expects a Traditional text, and misspells words that are the same in both scripts:
    俱乐部 becomes 具乐部. So only a character that Simplified Chinese does not use is written over.
    """
    traditional = not set(_ONLY_TRADITIONAL).isdisjoint(text)
    if not traditional and _in_gb2312(text):
        return text
    written = _macos(text) if IS_MACOS else _windows(text)
    if len(written) != len(text):
        return text
    pairs = list(zip(text, written))
    # GB2312 also lacks what a Simplified text uses: a long dash, the dot in a name, 啰, 镕. The
    # system leaves those as they are, so they do not tell that the text is Traditional.
    if not traditional and all(old == new or _in_gb2312(old) for old, new in pairs):
        return text
    also = _ALSO_TRADITIONAL + (_BY_THE_WORD if IS_MACOS else "")
    return "".join(new if old in also or not _in_gb2312(old) else old for old, new in pairs)


def _in_gb2312(text: str) -> bool:
    """Whether the character set of Simplified Chinese holds all of *text*."""
    try:
        text.encode("gb2312")
    except UnicodeEncodeError:
        return False
    return True


def _reads_traditional() -> bool:
    from kiro_crew.config import KiroCrewConfig

    cfg = KiroCrewConfig.load()
    chosen = (cfg.stt.language_code, cfg.dashboard.language, cfg.dashboard.preferred_language)
    return any(_traditional(str(tag or "")) for tag in (*chosen, *system_languages()))


def _traditional(tag: str) -> bool:
    """ "zh-TW", "zh_HK.UTF-8" and "yue-Hant-HK" are, "zh-CN" and "zh-Hans-HK" are not."""
    language, *rest = tag.partition(".")[0].replace("_", "-").lower().split("-")
    if language not in ("zh", "yue") or "hans" in rest:
        return False
    return not {"hant", "tw", "hk", "mo"}.isdisjoint(rest)


def _macos(text: str) -> str:
    lib, ref = ctypes.CDLL(_CF_PATH), ctypes.c_void_p
    lib.CFStringCreateMutable.restype = ref
    lib.CFStringCreateMutable.argtypes = [ref, ctypes.c_long]
    lib.CFStringAppendCString.argtypes = [ref, ctypes.c_char_p, ctypes.c_uint32]
    lib.CFStringTransform.restype = ctypes.c_ubyte
    lib.CFStringTransform.argtypes = [ref, ref, ref, ctypes.c_ubyte]
    lib.CFStringGetCString.restype = ctypes.c_ubyte
    lib.CFStringGetCString.argtypes = [ref, ctypes.c_char_p, ctypes.c_long, ctypes.c_uint32]
    lib.CFRelease.argtypes = [ref]
    made = []
    try:
        for words in (text, "Hant-Hans"):
            made.append(lib.CFStringCreateMutable(None, 0))
            lib.CFStringAppendCString(made[-1], words.encode(), _UTF8)
        out = ctypes.create_string_buffer(len(text) * 4 + 1)  # UTF-8 has at most four each
        done = lib.CFStringTransform(made[0], None, made[1], 0)
        done = done and lib.CFStringGetCString(made[0], out, len(out), _UTF8)
        return out.value.decode() if done else text
    finally:
        for string in made:
            lib.CFRelease(string)


def _windows(text: str) -> str:
    call = getattr(ctypes, "WinDLL")("kernel32").LCMapStringEx
    wide, size, ref = ctypes.c_wchar_p, ctypes.c_int, ctypes.c_void_p
    call.restype = size
    call.argtypes = [wide, ctypes.c_uint32, wide, size, wide, size, ref, ref, ctypes.c_ssize_t]
    units = len(text.encode("utf-16-le")) // 2
    out = ctypes.create_unicode_buffer(units + 1)
    done = call("zh-CN", _LCMAP_SIMPLIFIED_CHINESE, text, units, out, units, None, None, 0)
    return out.value.translate(_ON_WINDOWS) if done else text
