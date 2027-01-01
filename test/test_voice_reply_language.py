"""A built-in voice is given a Chinese, Japanese or Korean text only when it speaks it."""

from __future__ import annotations

import os
import plistlib
import sys
from contextlib import nullcontext
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, patch

import pytest
from voice_reply_helpers import _mock_subprocess

from kiro_crew import voice_reply
from kiro_crew.platform_compat import IS_WINDOWS
from kiro_crew.voice_reply_language import system_language, system_languages

#: As ``say -v '?'`` lists them, shortened. The first name leaves one space before its locale.
SAY = """\
Eddy (Chinese (China mainland)) zh_CN    # hello
Kyoko               ja_JP    # hello
Meijia              zh_TW    # hello
Milena              ru_RU    # hello
Samantha            en_US    # hello
Sinji               zh_HK    # hello
Tingting            zh_CN    # hello
Yuna                ko_KR    # hello
"""
VOICES = voice_reply._parse_system_voices(voice_reply.SYSTEM_ENGINE_SAY, SAY)
LANGUAGE = "kiro_crew.voice_reply_language"


@pytest.fixture(autouse=True)
def _english_system(_floor_monkeypatch: pytest.MonkeyPatch) -> None:
    _floor_monkeypatch.setattr(voice_reply, "system_language", lambda: "en-US", raising=False)


@pytest.mark.parametrize(
    ("text", "voice"),
    [
        ("你说的“时间”是指哪一个？", "Tingting"),
        ("我打开了 Safari Technology Preview", "Tingting"),
        ("レポートを保存しました。", "Kyoko"),
        ("GitHub Actionsの設定方法", "Kyoko"),
        ("完了しました。", "Kyoko"),
        ("設定の確認", "Kyoko"),
        ("設定方法の確認", "Tingting"),
        ("请点击“はい”确认，然后重新启动电脑。", "Tingting"),
        ("日文写作「はい」，韩文写作「네」，都表示同意。", "Tingting"),
        ("ﾊﾟｽﾜｰﾄﾞ", "Kyoko"),
        ("보고서를 저장했습니다.", "Yuna"),
        # every other text keeps the voice it has
        ("Отчёт готов.", ""),
        ("احسب قيمة α.", ""),
        ("The report is ready.", ""),
        ("The meeting with 王 is at noon.", ""),
        ("Следующая встреча с 王 состоится завтра.", ""),
        # short: the Chinese voice reads both, an English one makes noise of the name
        ("Please call 王小明.", "Tingting"),
        ("일본어로 사과는 りんご라고 합니다.", "Yuna"),
        ("「김」は誰？", "Kyoko"),
        ("12:30", ""),
    ],
)
def test_the_voice_named_for_a_text(text: str, voice: str) -> None:
    languages = voice_reply.languages_for(text)
    assert (voice_reply.voice_for(languages, "", VOICES) if languages else "") == voice


@pytest.mark.parametrize(
    ("chosen", "voice"),
    [
        ("Samantha", "Tingting"),
        ("Meijia", "Meijia"),
        ("Eddy (Chinese (China mainland))", "Eddy (Chinese (China mainland))"),
        ("Kyoko", "Kyoko"),  # "done" is written the same in Japanese
        ("Gone", "Tingting"),
        ("zh", "Tingting"),  # the name another engine has for it
        ("", "Tingting"),
    ],
)
def test_a_chosen_voice_that_speaks_it_is_kept(chosen: str, voice: str) -> None:
    assert voice_reply.voice_for(voice_reply.languages_for("完了"), chosen, VOICES) == voice


@pytest.mark.parametrize(
    ("system", "text", "voice"),
    [
        ("en-US", "完了。", "Tingting"),
        ("", "完了。", "Tingting"),
        ("zh-Hans-US", "完了。", "Tingting"),
        ("zh-Hant-HK", "会议在明天。", "Sinji"),
        ("zh_HK.UTF-8", "会议在明天。", "Sinji"),
        ("yue-Hant-HK", "会议在明天。", "Sinji"),
        ("yue-Hans-CN", "会议在明天。", "Sinji"),
        ("wuu-Hans-CN", "会议在明天。", "Tingting"),  # with no voice of it
        ("zh-Hant-TW", "会议在明天。", "Meijia"),
        ("zh-Hant", "会议在明天。", "Meijia"),
        ("ja-JP", "完了。", "Kyoko"),
        ("ja-JP", "通知設定を変更。", "Kyoko"),
        ("ja-JP", "設定方法の確認", "Kyoko"),
        # what names its language is read in it anywhere
        ("zh-Hant-HK", "完了しました。", "Kyoko"),
        ("ja-JP", "보고서를 저장했습니다.", "Yuna"),
    ],
)
def test_with_no_voice_chosen_the_systems_own_comes_first(
    system: str, text: str, voice: str
) -> None:
    assert voice_reply.voice_for(voice_reply.languages_for(text), "", VOICES, system) == voice


def test_a_voice_of_another_spoken_chinese() -> None:
    rows = [*VOICES, {"id": "Nannan", "name": "Nannan", "language": "wuu-CN"}]
    languages = voice_reply.languages_for("会议在明天。")
    assert voice_reply.voice_for(languages, "", rows, "wuu-Hans-CN") == "Nannan"
    assert voice_reply.voice_for(languages, "Nannan", rows, "en-US") == "Nannan"
    assert voice_reply.voice_for(languages, "", rows, "en-US") == "Tingting"


@pytest.mark.parametrize(("mandarin", "cantonese"), [("cmn", "yue"), ("zh", "zh-yue")])
def test_cantonese_of_espeak_is_hong_kongs(mandarin: str, cantonese: str) -> None:
    codes = ("en", "ja", mandarin, cantonese)
    rows = [{"id": code, "name": code, "language": code} for code in codes]
    languages = voice_reply.languages_for("会议在明天。")
    named = [voice_reply.voice_for(languages, "", rows, at) for at in ("zh_HK", "zh_CN")]
    assert named == [cantonese, mandarin]


def _windows(monkeypatch: pytest.MonkeyPatch, shown: int, preferred: object, region: str) -> None:
    """*preferred* is the list in the registry, or what reading it raises."""

    def name(out: Any, _room: int) -> int:
        out.value = region
        return len(region) and len(region) + 1

    def value(_key: object, name: str) -> tuple[object, int]:
        assert name == "Languages"
        if isinstance(preferred, Exception):
            raise preferred
        return preferred, 7

    kernel = SimpleNamespace(GetUserDefaultUILanguage=lambda: shown, GetUserDefaultLocaleName=name)
    monkeypatch.setattr("ctypes.windll", SimpleNamespace(kernel32=kernel), raising=False)
    winreg = SimpleNamespace(
        HKEY_CURRENT_USER=1, OpenKey=lambda _root, _path: nullcontext(), QueryValueEx=value
    )
    monkeypatch.setitem(sys.modules, "winreg", winreg)
    monkeypatch.setattr(f"{LANGUAGE}.IS_MACOS", False)
    monkeypatch.setattr(f"{LANGUAGE}.IS_WINDOWS", True)


@pytest.mark.parametrize(
    ("preferred", "region", "tags"),
    [
        (["en-US", "zh-Hant-TW"], "en-US", ["en_US", "en-US", "zh-Hant-TW", "en-US"]),
        (["en-US"], "zh-TW", ["en_US", "en-US", "zh-TW"]),
        (FileNotFoundError(), "zh-TW", ["en_US", "zh-TW"]),  # a list that was never changed
    ],
)
def test_windows_counts_the_preferred_languages_and_the_region(
    monkeypatch: pytest.MonkeyPatch, preferred: object, region: str, tags: list[str]
) -> None:
    _windows(monkeypatch, 0x0409, preferred, region)
    assert system_languages() == tags


@pytest.mark.parametrize(("preferred", "region"), [(PermissionError(), "en-US"), ([], "")])
def test_windows_languages_that_can_not_be_read_are_not_an_empty_list(
    monkeypatch: pytest.MonkeyPatch, preferred: object, region: str
) -> None:
    _windows(monkeypatch, 0x0409, preferred, region)
    with pytest.raises(OSError):
        system_languages()
    assert system_language() == ""


@pytest.mark.skipif(not IS_WINDOWS, reason="reads the languages of Windows itself")
def test_the_real_languages_of_windows() -> None:
    """If this raised, every text would silently stay as the recognizer wrote it."""
    _shown, *others = system_languages()
    assert others and all(tag.partition("-")[0].isalpha() for tag in others)


def test_the_first_language_of_each_system(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    def on(system: str) -> str:
        monkeypatch.setattr(f"{LANGUAGE}.IS_MACOS", system == "mac")
        monkeypatch.setattr(f"{LANGUAGE}.IS_WINDOWS", system == "windows")
        return system_language()

    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    assert on("mac") == ""  # it can not be read
    with pytest.raises(OSError):
        system_languages()
    file = tmp_path / "Library" / "Preferences" / ".GlobalPreferences.plist"
    file.parent.mkdir(parents=True)
    file.write_bytes(plistlib.dumps({"AppleLanguages": ["zh-Hant-HK", "en"]}))
    assert on("mac") == "zh-Hant-HK"
    _windows(monkeypatch, shown=0x0C04, preferred=["en-US"], region="en-US")
    assert on("windows") == "zh_HK"
    for name in ("LC_ALL", "LC_MESSAGES"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("LANG", "ja_JP.UTF-8")
    assert on("linux") == "ja_JP.UTF-8"


@pytest.mark.parametrize("chosen", ["Tingting", "Meijia", ""])
@pytest.mark.parametrize(
    "quoted",
    [
        "",
        "按钮的日文是「はい」。",
        "按钮的韩文是「확인」。",
        "日文是「はい」和「いいえ」，韩文是「확인」。",
    ],
)
def test_a_quoted_word_leaves_a_long_chinese_reply_chinese(chosen: str, quoted: str) -> None:
    text = "构建已经通过，我把结果放在桌面上了。" * 20 + quoted
    voice = voice_reply.voice_for(voice_reply.languages_for(text), chosen, VOICES)
    assert voice == (chosen or "Tingting")


def test_with_no_voice_for_it_the_choice_stands() -> None:
    english = [row for row in VOICES if row["language"] == "en-US"]
    assert voice_reply.voice_for(("ko",), "Samantha", english) == "Samantha"
    assert voice_reply.voice_for(("ko",), "", english) == ""
    japanese = [row for row in VOICES if row["language"] in ("en-US", "ja-JP")]
    assert voice_reply.voice_for(voice_reply.languages_for("请稍等。"), "", japanese) == ""


def test_the_largest_voice_of_the_language_is_taken() -> None:
    more = [{"id": n, "name": n, "language": "zh-CN"} for n in ("Lili (Premium)", "Yue (Enhanced)")]
    assert voice_reply.voice_for(("zh",), "", [*VOICES, more[1]]) == "Yue (Enhanced)"
    assert voice_reply.voice_for(("zh",), "", [*VOICES, *more]) == "Lili (Premium)"


def test_espeak_names_mandarin_its_own_way() -> None:
    rows = [{"id": code, "name": code, "language": code} for code in ("cmn", "en", "yue")]
    assert voice_reply.voice_for(voice_reply.languages_for("你好"), "", rows) == "cmn"
    assert voice_reply.voice_for(voice_reply.languages_for("你好"), "yue", rows) == "yue"
    assert voice_reply.voice_for(voice_reply.languages_for("你好"), "cmn+f3", rows) == "cmn+f3"


async def _spoken_with(texts: list[str], *, gone: str = "") -> tuple[list[str], int]:
    """The ``-v`` of each synthesis, and how often the voices were listed.
    *gone*: a voice that is listed the first time and speaks no more."""
    used: list[str] = []
    listed = 0

    async def spawn(*cmd: Any, **_kw: Any) -> Any:
        nonlocal listed
        if cmd[-2:] == ("-v", "?"):
            listed += 1
            rows = SAY.splitlines(keepends=True)
            left = [row for row in rows if listed == 1 or not gone or not row.startswith(gone)]
            return _mock_subprocess(stdout="".join(left).encode())
        used.append(cmd[cmd.index("-v") + 1] if "-v" in cmd else "")
        Path(cmd[cmd.index("-o") + 1]).write_bytes(b"RIFF" + bytes(200))
        return _mock_subprocess(returncode=1 if gone and used[-1] == gone else 0)

    async def plain(cmd: list[str], *_a: Any, **_kw: Any) -> Any:
        return list(cmd), {}, None

    engine = (voice_reply.SYSTEM_ENGINE_SAY, "/usr/bin/say")
    with (
        patch.object(voice_reply, "resolve_system_tts", return_value=engine),
        patch.object(voice_reply, "cgroup_scope_argv", side_effect=lambda cmd: cmd),
        patch.object(voice_reply, "sandboxed_spawn_argv_async", side_effect=plain),
        patch("asyncio.create_subprocess_exec", side_effect=spawn),
    ):
        for text in texts:
            if path := await voice_reply.synthesize_speech(text, provider="system"):
                os.unlink(path)
    return used, listed


@pytest.mark.asyncio
async def test_a_chinese_sentence_is_not_read_by_the_english_default() -> None:
    texts = ["你说的“时间”是指哪一个？", "The report is ready.", "会议在 10:30 开始。"]
    assert await _spoken_with(texts) == (["Tingting", "", "Tingting"], 1)


@pytest.mark.asyncio
async def test_a_hong_kong_system_hears_cantonese(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(voice_reply, "system_language", lambda: "zh-Hant-HK")
    assert await _spoken_with(["会议在 10:30 开始。"]) == (["Sinji"], 1)


@pytest.mark.asyncio
async def test_a_voice_that_is_gone_costs_no_sentence() -> None:
    eddy = "Eddy (Chinese (China mainland))"
    assert await _spoken_with(["你好。", "你好。"], gone="Tingting") == (
        ["Tingting", eddy, eddy],
        2,
    )


@pytest.mark.asyncio
async def test_a_voice_that_fails_and_is_still_there_is_not_tried_twice() -> None:
    with patch.object(voice_reply, "_run_tts_subprocess", AsyncMock(return_value=False)) as run:
        assert await _spoken_with(["你好。"]) == ([], 2)
    assert run.await_count == 1


@pytest.mark.asyncio
async def test_voices_that_can_not_be_listed_change_nothing() -> None:
    failing = AsyncMock(side_effect=voice_reply.SystemVoiceProbeError("no list"))
    with patch.object(voice_reply, "list_system_voices", failing):
        assert await voice_reply._voice_that_reads("你好。", "Samantha") == "Samantha"


@pytest.mark.asyncio
async def test_the_voices_are_listed_again_after_an_hour(monkeypatch: pytest.MonkeyPatch) -> None:
    """A voice that was installed meanwhile is found."""
    listing = AsyncMock(side_effect=[[], VOICES])
    now = [1000.0]
    monkeypatch.setattr(voice_reply, "list_system_voices", listing)
    monkeypatch.setattr(voice_reply, "time", SimpleNamespace(monotonic=lambda: now[0]))
    assert await voice_reply._voice_that_reads("你好。", "") == ""
    now[0] += 3599
    assert await voice_reply._voice_that_reads("你好。", "") == ""
    now[0] += 1
    assert await voice_reply._voice_that_reads("你好。", "") == "Tingting"


@pytest.mark.asyncio
async def test_a_failed_listing_is_waited_for_once(monkeypatch: pytest.MonkeyPatch) -> None:
    now = [1000.0]

    async def stalls() -> list[dict[str, str]]:
        now[0] += 15
        raise voice_reply.SystemVoiceProbeError("timed out")

    listing = AsyncMock(side_effect=stalls)
    monkeypatch.setattr(voice_reply, "list_system_voices", listing)
    monkeypatch.setattr(voice_reply, "time", SimpleNamespace(monotonic=lambda: now[0]))
    for _ in range(3):
        assert await voice_reply._voice_that_reads("你好。", "Samantha") == "Samantha"
    assert listing.await_count == 1

    # The next synthesis after the pause asks again.
    now[0] += voice_reply._LISTING_COOLDOWN_SECS - 1  # counted from the end of the failure
    assert await voice_reply._voice_that_reads("你好。", "Samantha") == "Samantha"
    assert listing.await_count == 1
    now[0] += 1
    assert await voice_reply._voice_that_reads("你好。", "Samantha") == "Samantha"
    assert listing.await_count == 2

    # Settings asks at once, and what it finds serves the next sentence.
    listing.side_effect = [VOICES]
    assert await voice_reply.system_voices() == VOICES
    assert await voice_reply._voice_that_reads("你好。", "Samantha") == "Tingting"
    assert listing.await_count == 3

    # Another listing that began before that one and fails after it hides nothing.
    monkeypatch.setattr(voice_reply, "_system_voices_failed_at", now[0])
    assert await voice_reply._voice_that_reads("你好。", "Samantha") == "Tingting"
