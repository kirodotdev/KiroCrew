"""Chinese that the recognizer wrote in Traditional characters comes out in Simplified ones."""

from __future__ import annotations

import ctypes
from types import SimpleNamespace

import numpy as np
import pytest
from stt_engine_helpers import _FakeBinding, _make_native, fake_engine_fixture  # noqa: F401

from kiro_crew.config import KiroCrewConfig
from kiro_crew.platform_compat import IS_MACOS, IS_WINDOWS
from kiro_crew.stt import chinese_script
from kiro_crew.stt import engine as engine_mod

pytestmark = pytest.mark.usefixtures("fresh_darwin_libc_handles")

REAL_CALL = chinese_script._macos
HEARD, SHOWN = "重新啟動電腦,檢查無線網絡。", "重新启动电脑,检查无线网络。"
#: What the Mac writes for a character alone. The second row is right only in some words.
MAC = str.maketrans(
    "重啟動電腦檢查無線網絡顯樂賽車給燥關於後徵夥麽菸摺餅" + "俱阪跤藉著乾",
    "重启动电脑检查无线网络显乐赛车给燥关于后征伙么烟折饼" + "具坂交借着干",
)


#: Windows leaves these as they are.
LEFT = str.maketrans(dict.fromkeys(chinese_script._ALSO_TRADITIONAL + "著"))
WINDOWS = {old: new for old, new in MAC.items() if old not in LEFT}


def _mac(text: str) -> str:
    return text.translate(MAC)


@pytest.fixture(autouse=True)
def a_mac_of_a_person_without_chinese_settings(_floor_monkeypatch):
    """The system's own call is a double that knows these characters."""
    _floor_monkeypatch.setattr(chinese_script, "IS_MACOS", True)
    _floor_monkeypatch.setattr(chinese_script, "IS_WINDOWS", False)
    _floor_monkeypatch.setattr(chinese_script, "_macos", _mac)
    _floor_monkeypatch.setattr(chinese_script, "system_languages", lambda: ["en-US"])
    _settings(_floor_monkeypatch)


def _settings(monkeypatch, speech="auto", app="", replies=""):
    cfg = SimpleNamespace(
        stt=SimpleNamespace(language_code=speech),
        dashboard=SimpleNamespace(language=app, preferred_language=replies),
    )
    monkeypatch.setattr(KiroCrewConfig, "load", lambda: cfg)


def _shown(heard: str) -> str:
    return chinese_script.for_the_person([heard])[0]


class _Binding(_FakeBinding):
    def __init__(self, language: str) -> None:
        super().__init__()
        self._language = language

    def whisper_full_lang_id(self, _ctx) -> int:
        return 7

    def whisper_lang_str(self, number: int) -> str:
        return self._language if number == 7 else ""


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("binding", "text"),
    [
        (_Binding("zh"), SHOWN + "以后"),
        (_Binding("ja"), HEARD + "以後"),  # the same characters are right in Japanese
        (_FakeBinding(), HEARD + "以後"),  # it does not tell the language
    ],
)
async def test_only_a_decode_in_chinese_is_rewritten(fake_engine, monkeypatch, binding, text):
    eng, fake = fake_engine
    await eng.ensure_loaded("base", "")
    monkeypatch.setattr(engine_mod, "_whisper_binding", lambda: binding)
    _make_native(monkeypatch, fake, (HEARD + "以後",))
    assert await eng.decode(np.zeros(16000, dtype=np.float32)) == text


@pytest.mark.asyncio
async def test_a_decode_reads_the_languages_once(fake_engine, monkeypatch):
    eng, fake = fake_engine
    await eng.ensure_loaded("base", "")
    asked = []
    monkeypatch.setattr(chinese_script, "system_languages", lambda: asked.append(1) or ["en-US"])
    monkeypatch.setattr(engine_mod, "_whisper_binding", lambda: _Binding("zh"))
    _make_native(monkeypatch, fake, ("重新啟動", "電腦"))
    assert await eng.decode(np.zeros(16000, dtype=np.float32)) == "重新启动 电脑"
    assert asked == [1]


@pytest.mark.parametrize("tag", ["zh-CN", "zh_CN.UTF-8", "zh-Hans-HK", "zh", "auto", "", "en-HK"])
def test_a_person_without_traditional_chinese_gets_simplified(monkeypatch, tag):
    _settings(monkeypatch, speech=tag, app=tag, replies=tag)
    monkeypatch.setattr(chinese_script, "system_languages", lambda: [tag])
    assert _shown(HEARD) == SHOWN


@pytest.mark.parametrize("tag", ["zh-TW", "zh_HK.UTF-8", "zh-Hant", "zh-Hant-CN", "yue-HK"])
@pytest.mark.parametrize("where", ["speech", "app", "replies", "system"])
def test_a_person_with_traditional_chinese_keeps_it(monkeypatch, where, tag):
    if where == "system":  # also as the second language of an English system
        monkeypatch.setattr(chinese_script, "system_languages", lambda: ["en-US", tag])
    else:
        _settings(monkeypatch, **{where: tag})
    assert _shown(HEARD) == HEARD


def _fails(_text):
    raise OSError("no such library")


@pytest.mark.parametrize("call", [_fails, lambda text: text[:-1], lambda text: ""])
def test_a_call_that_fails_leaves_the_text(monkeypatch, call):
    monkeypatch.setattr(chinese_script, "_macos", call)
    assert _shown(HEARD) == HEARD


@pytest.mark.parametrize(
    ("owner", "name"), [(KiroCrewConfig, "load"), (chinese_script, "system_languages")]
)
def test_languages_that_can_not_be_read_leave_the_text(monkeypatch, owner, name):
    monkeypatch.setattr(owner, name, lambda: _fails(""))
    assert _shown(HEARD) == HEARD


def test_linux_leaves_the_text(monkeypatch):
    monkeypatch.setattr(chinese_script, "IS_MACOS", False)
    assert _shown(HEARD) == HEARD


#: The same word in both scripts. The system misspells nearly all of them in a Simplified text.
SAME = ["显著提高", "俱乐部", "摔跤", "大阪", "专著", "以风景著称", "慰藉"]
SAME += ["乾隆皇帝", "乾坤", "於先生", SHOWN, ""]
#: GB2312 lacks a character of each: a dash, the dot in a name, 啰, 〇, 镕.
SAME += ["乾隆\u2014清朝的皇帝", "於先生\u2013你好", "马克·吐温的作品显著影响了他"]
SAME += ["他很啰嗦,但效果显著", "二〇二六年效果显著", "朱镕基的作品显著"]
#: The same characters inside a Traditional text.
INSIDE = [
    ("俱樂部", "俱乐部"),
    ("摔跤比賽", "摔跤比赛"),
    ("大阪的車站", "大阪的车站"),
    ("給我慰藉", "给我慰藉"),
    ("關於", "关于"),
    ("餅乾", "饼干"),
    ("檢查\u2014餅乾", "检查\u2014饼干"),
]


@pytest.mark.parametrize("mac", [True, False])
@pytest.mark.parametrize("text", SAME)
def test_a_text_that_is_simplified_stays(monkeypatch, text, mac):
    monkeypatch.setattr(chinese_script, "IS_MACOS", mac)
    monkeypatch.setattr(chinese_script, "IS_WINDOWS", not mac)
    asked = []
    call = "_macos" if mac else "_windows"
    monkeypatch.setattr(chinese_script, call, lambda heard: asked.append(heard) or _mac(heard))
    assert _shown(text) == text
    assert asked == ([] if chinese_script._in_gb2312(text) else [text])


#: GB2312 holds each of these, so the character set does not tell that they are Traditional.
ALONE = list(zip(chinese_script._ONLY_TRADITIONAL, "后征伙么烟折", strict=True))
LATER = [("以後再看", "以后再看"), ("檢查電腦,以後再看", "检查电脑,以后再看")]
#: The same on both systems.
BOTH = [*INSIDE, *LATER, *ALONE, ("關於乾燥", "关于干燥"), *((text, text) for text in SAME)]


@pytest.mark.parametrize(("heard", "shown"), BOTH)
def test_only_what_simplified_text_does_not_use_is_written_over(heard, shown):
    assert _shown(heard) == shown


@pytest.mark.parametrize(("mac", "shown"), [(True, "显着"), (False, "显著")])
def test_only_the_mac_decides_by_the_word(monkeypatch, mac, shown):
    """The double knows no words, so it is wrong here, as a system that reads no context would be."""
    monkeypatch.setattr(chinese_script, "IS_MACOS", mac)
    monkeypatch.setattr(chinese_script, "IS_WINDOWS", not mac)
    monkeypatch.setattr(chinese_script, "_windows", _mac)
    assert _shown("顯著") == shown


@pytest.mark.parametrize(("heard", "shown"), BOTH)
def test_windows_writes_over_what_its_call_leaves(monkeypatch, heard, shown):
    def call(_locale, _flags, source, _size, out, *_rest):
        out.value = source.translate(WINDOWS)
        return len(source)

    kernel = SimpleNamespace(LCMapStringEx=call)
    monkeypatch.setattr(ctypes, "WinDLL", lambda _name: kernel, raising=False)
    monkeypatch.setattr(chinese_script, "IS_MACOS", False)
    monkeypatch.setattr(chinese_script, "IS_WINDOWS", True)
    assert _shown(heard) == shown


@pytest.mark.parametrize(("answer", "text"), [(SHOWN, SHOWN), ("", HEARD)])
def test_windows_is_asked_for_simplified_characters(monkeypatch, answer, text):
    asked = []

    def call(locale, flags, source, size, out, room, *rest):
        asked.append((locale, flags, source, size, room, rest))
        out.value = answer
        return len(answer)

    kernel = SimpleNamespace(LCMapStringEx=call)
    monkeypatch.setattr(ctypes, "WinDLL", lambda _name: kernel, raising=False)
    monkeypatch.setattr(chinese_script, "IS_MACOS", False)
    monkeypatch.setattr(chinese_script, "IS_WINDOWS", True)
    assert _shown(HEARD) == text
    size = len(HEARD)
    assert asked == [("zh-CN", 0x02000000, HEARD, size, size, (None, None, 0))]


class _CoreFoundation:
    """The five calls. Each string is a number, and its text is kept until it is released."""

    def __init__(self, *, writes: bool = True, reads: bool = True) -> None:
        self.kept: dict[int, str] = {}
        self.asked: list[tuple[str, str]] = []
        self.released: list[int] = []

        def create(_allocator, _limit):
            self.kept[len(self.kept) + 1] = ""
            return len(self.kept)

        def append(string, words, encoding):
            assert encoding == 0x08000100
            self.kept[string] += words.decode()

        def transform(string, _range, name, reverse):
            assert not reverse
            self.asked.append((self.kept[string], self.kept[name]))
            self.kept[string] = _mac(self.kept[string])
            return writes

        def read(string, out, room, encoding):
            assert encoding == 0x08000100
            data = self.kept[string].encode()
            assert len(data) < room
            out.value = data
            return reads

        self.CFStringCreateMutable = create
        self.CFStringAppendCString = append
        self.CFStringTransform = transform
        self.CFStringGetCString = read
        self.CFRelease = lambda string: self.released.append(string)


@pytest.mark.parametrize(
    ("answers", "text"),
    [({}, SHOWN + "😀"), ({"writes": False}, None), ({"reads": False}, None)],
)
def test_the_mac_is_asked_for_simplified_characters(monkeypatch, answers, text):
    library, heard = _CoreFoundation(**answers), HEARD + "😀"
    monkeypatch.setattr(ctypes, "CDLL", lambda _path: library)
    monkeypatch.setattr(chinese_script, "_macos", REAL_CALL)
    assert _shown(heard) == (text or heard)
    assert library.asked == [(heard, "Hant-Hans")]
    assert library.released == [1, 2]


def test_the_mac_releases_what_it_made_when_a_call_fails(monkeypatch):
    library = _CoreFoundation()
    library.CFStringTransform = lambda *_args: _fails("")
    monkeypatch.setattr(ctypes, "CDLL", lambda _path: library)
    monkeypatch.setattr(chinese_script, "_macos", REAL_CALL)
    assert _shown(HEARD) == HEARD
    assert library.released == [1, 2]


REAL = [
    (HEARD, SHOWN),
    ("撈出來,趁熱吃。", "捞出来,趁热吃。"),
    ("Open 電腦 now 😀", "Open 电脑 now 😀"),
    ("顯著提高", "显著提高"),
    ("效率顯著提高\u2014真的", "效率显著提高\u2014真的"),
    ("以風景著稱", "以风景著称"),
    ("專著", "专著"),
    ("著名的設計師", "著名的设计师"),
    ("甚至電腦", "甚至电脑"),
    ("關於以後的特徵", "关于以后的特征"),
    *BOTH,
]
#: Only macOS reads the word.
REAL_MAC = [
    ("看著我寫", "看着我写"),
    ("甚麼時候", "什么时候"),
    ("乾淨的餅乾", "干净的饼干"),
    ("扭轉乾坤", "扭转乾坤"),
    ("宮商角徵羽", "宫商角徵羽"),
]


@pytest.mark.skipif(not (IS_MACOS or IS_WINDOWS), reason="the system has nothing for it")
@pytest.mark.parametrize(("heard", "shown"), REAL + (REAL_MAC if IS_MACOS else []))
def test_the_real_call_of_this_system(monkeypatch, heard, shown):
    monkeypatch.setattr(chinese_script, "IS_MACOS", IS_MACOS)
    monkeypatch.setattr(chinese_script, "IS_WINDOWS", IS_WINDOWS)
    monkeypatch.setattr(chinese_script, "_macos", REAL_CALL)
    assert _shown(heard) == shown
