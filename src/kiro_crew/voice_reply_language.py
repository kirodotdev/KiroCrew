"""Which of the host's voices reads a Chinese, Japanese or Korean text.

A built-in voice reads one language. Given one of these it does not fail: the English default of
macOS reads Chinese as a long row of noise. So such a text names a voice of its own language, when
the host has one. Every other text keeps the voice it has.
"""

from __future__ import annotations

import ctypes
import locale
import os
import plistlib
import unicodedata
from collections import Counter
from pathlib import Path
from typing import Any

from kiro_crew.platform_compat import IS_MACOS, IS_WINDOWS

#: The voice languages that read a text, the first one first. ``cmn`` and ``yue`` are how
#: ``espeak-ng`` names Chinese; the last three are spoken by few voices, and read the same text.
_JAPANESE, _KOREAN = ("ja",), ("ko",)
_CHINESE = ("zh", "cmn", "yue", "wuu", "nan", "hak")
#: One of these letters weighs as much as this many of an alphabet, so an app's name leaves a
#: Chinese sentence Chinese, and a Chinese name leaves a longer English reply English. A short one
#: with a name ("Call 王小明.") goes to the Chinese voice on purpose: that voice reads English with
#: an accent, and an English voice makes noise of the name.
_WEIGHT = 8
#: Kana, or hangul, decides from one for this many Chinese characters: a quoted word in a Chinese
#: reply does not. So "設定の確認" is Japanese, and "設定方法の確認" only on a Japanese system.
#: ``reply_language.detect`` asks for more kana, which drops the first too, takes two quoted words
#: for Japanese at any length, and then names no language to pick a voice by.
_SHARE = 4


def languages_for(text: str) -> tuple[str, ...]:
    """The languages whose voices read *text*, or none when it keeps the voice it has."""
    # NFKC makes a half-width kana the letter it is.
    letters = [ch for ch in unicodedata.normalize("NFKC", text) if ch.isalpha()]
    found = Counter(unicodedata.name(ch, "").partition(" ")[0] for ch in letters)
    kana, hangul = found["HIRAGANA"] + found["KATAKANA"], found["HANGUL"]
    ours = kana + hangul + found["CJK"]
    if ours * _WEIGHT <= len(letters) - ours:
        return ()
    if max(kana, hangul) * _SHARE < found["CJK"]:
        return _CHINESE
    return _JAPANESE if kana >= hangul else _KOREAN


def voice_for(
    languages: tuple[str, ...], voice: str, voices: list[dict[str, str]], system: str = ""
) -> str:
    """*voice* when it is known to speak one of *languages*. Else the best of *voices* that does,
    also for ``""``: what the engine's default speaks is not known. One of the language and region
    of *system* comes first: Cantonese in Hong Kong. *voice* when there is none."""
    named = (voice, voice.partition("+")[0])  # "ja+f3" is a variant of the espeak-ng voice "ja"
    speaks = next((_base(row["language"]) for row in voices if row["id"] in named), "")
    # A Japanese text can do without kana, so a chosen Japanese voice stays for this one.
    if speaks in languages or (speaks in _JAPANESE and languages == _CHINESE):
        return voice
    home = _place(system)
    if languages == _CHINESE and home[0] in _JAPANESE:  # the same text can be Japanese there
        languages = (*_JAPANESE, *languages)
    fits = [row for row in voices if _base(row["language"]) in languages]
    return min(fits, key=lambda row: _rank(row, languages, home))["id"] if fits else voice


def _rank(
    row: dict[str, str], languages: tuple[str, ...], home: tuple[str, str]
) -> tuple[bool, int, str, int]:
    """The system's own first, then the language, its region (mainland Chinese is first), then how
    good the voice sounds. The plain name of macOS is a full voice; one with its language in
    brackets is a small one."""
    marks = ("(Premium)" in row["name"], "(Enhanced)" in row["name"], "(" not in row["name"], True)
    language = row["language"]
    return _place(language) != home, languages.index(_base(language)), language, marks.index(True)


def _place(tag: str) -> tuple[str, str]:
    """The language of *tag*, and for Chinese which one is spoken: "zh-Hant-HK", "zh_HK.UTF-8" and
    "yue-Hans-CN" are ("zh", "hk"), for Cantonese. A spoken language in the tag goes before its
    region."""
    language, *rest = tag.partition(".")[0].replace("_", "-").lower().split("-")
    if language not in _CHINESE:
        return language, ""
    spoken = next((code for code in _CHINESE[2:] if code in (language, *rest)), "")
    if spoken:  # in *rest* for "zh-yue" of the older espeak
        return "zh", "hk" if spoken == "yue" else spoken
    named = next((part for part in rest if part in ("hk", "tw", "cn")), "")
    return "zh", named or ("cn" if language == "cmn" else "tw" if "hant" in rest else "")


def system_language() -> str:
    """BLOCKING. The tag of the system's first language, or ``""``. It only ranks voices: the
    voice of the system can be another."""
    try:
        return system_languages()[0]
    except Exception:
        return ""


def system_languages() -> list[str]:
    """BLOCKING. The tags of the languages the person has in the system, the one it is shown in
    first. Raises when they can not be read."""
    if IS_MACOS:
        path = Path.home() / "Library" / "Preferences" / ".GlobalPreferences.plist"
        return [str(tag) for tag in plistlib.loads(path.read_bytes())["AppleLanguages"]]
    if IS_WINDOWS:
        return _windows_languages()
    names = ("LC_ALL", "LC_MESSAGES", "LANG")
    return [next((os.environ[name] for name in names if os.environ.get(name)), "")]


#: Where Windows keeps the list of Settings, Time & language, Preferred languages.
_WINDOWS_PROFILE = r"Control Panel\International\User Profile"
_LOCALE_NAME_MAX = 85  # LOCALE_NAME_MAX_LENGTH


def _windows_languages() -> list[str]:
    """The display language, the list of preferred languages and the region's format.
    ``GetUserPreferredUILanguages`` names only the languages that Windows can be shown in."""
    import winreg as _winreg

    winreg: Any = _winreg
    kernel = getattr(ctypes, "windll").kernel32
    shown = locale.windows_locale.get(kernel.GetUserDefaultUILanguage(), "")
    region = ctypes.create_unicode_buffer(_LOCALE_NAME_MAX)
    if not kernel.GetUserDefaultLocaleName(region, _LOCALE_NAME_MAX):
        raise OSError("the region can not be read")
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, _WINDOWS_PROFILE) as key:
            preferred = winreg.QueryValueEx(key, "Languages")[0]
    except FileNotFoundError:  # a profile whose list was never changed
        preferred = []
    return [shown, *map(str, preferred), region.value]


def _base(language: str) -> str:
    return language.replace("_", "-").partition("-")[0].lower()
