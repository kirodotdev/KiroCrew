"""A labelled credential written in Chinese or Japanese text, with full-width forms.

A key glued after CJK text or punctuation reads as a key after a blank, a full-width
separator or label letter reads as its ASCII form, and an unquoted value ends at CJK
punctuation. CJK prose that only names a key stays as written. Synthetic values only.
"""

from __future__ import annotations

import random
import unicodedata

import pytest
from named_cases_helpers import named_cases
from redaction_structured_cases import assert_linear_work

from kiro_crew.security import StreamRedactor, redact
from kiro_crew.security.redaction_structured import charsets, encoded, known_key
from kiro_crew.security.redaction_structured.compat import closer_end, ends_word
from kiro_crew.security.redaction_structured.engine import redact_hits
from kiro_crew.security.redaction_structured.stream import CONTEXT
from kiro_crew.security.redaction_structured.stream import StreamRedactor as StructuredStream
from kiro_crew.security.redaction_structured.table import TABLE
from kiro_crew.testing.synthetic_credentials import (
    SAMPLE_AWS_SECRET,
    SAMPLE_SLACK_BOT_TOKEN,
    github_classic,
    synth,
)

TAG = "[REDACTED: credential]"
PW = "Zq8vLm2Kd9pRt4"


@pytest.mark.parametrize("before", ["密钥", "密钥：", "密钥，", "（", "パスワード"])
def test_a_known_key_glued_after_cjk_is_read(before: str) -> None:
    text = f"{before}aws_secret_access_key={SAMPLE_AWS_SECRET}好"
    assert redact(text) == f"{before}aws_secret_access_key={TAG}好"


def test_an_upper_case_env_key_glued_after_cjk_is_read() -> None:
    assert redact(f"密码DB_PASSWORD={PW}") == f"密码DB_PASSWORD={TAG}"


_FULL_WIDTH_SEPARATOR = named_cases(
    "test_a_full_width_separator_is_read",
    ("text", "want"),
    [
        (f"password：{PW}，下一个", f"password：{TAG}，下一个"),
        (f"password＝{PW}。", f"password＝{TAG}。"),
        (f"api_key：{PW}{PW}，下一个", f"api_key：{TAG}，下一个"),
        (f"aws_secret_access_key：{SAMPLE_AWS_SECRET}", f"aws_secret_access_key：{TAG}"),
        (f"DB_PASSWORD＝{PW}", f"DB_PASSWORD＝{TAG}"),
        (f"--password＝{PW}", f"--password＝{TAG}"),
        ('{"password"："' + PW + '"}', '{"password"："' + TAG + '"}'),
        (f"password：\u3000{PW}", f"password：\u3000{TAG}"),
        # A quoted value closes only on its opening quote as written.
        ('password："abc\uff02defghi"', f'password："{TAG}"'),
        ('password："ab\uff02cdefghij"', f'password："{TAG}"'),
        (f"password：\uff02{PW}\uff02", f"password：\uff02{TAG}\uff02"),
        # A value that starts with a non-ASCII character outside CJK text is read.
        ("password：\u00e9Ab3dEf9h", f"password：{TAG}"),
        ("password：\U0001f511Ab3dEf9h", f"password：{TAG}"),
        ("password：\uff04Ab3dEf9h", f"password：{TAG}"),
        ("password：\u2605Ab3dEf9h，好", f"password：{TAG}，好"),
    ],
)

_FULL_WIDTH_LABEL = named_cases(
    "test_a_full_width_label_is_read",
    ("text", "want"),
    [
        (f"ｐａｓｓｗｏｒｄ={PW}，好", f"ｐａｓｓｗｏｒｄ={TAG}，好"),
        (f"ｐａｓｓｗｏｒｄ: {PW}", f"ｐａｓｓｗｏｒｄ: {TAG}"),
        (f"ＡＷＳ_SECRET_ACCESS_KEY={SAMPLE_AWS_SECRET}", f"ＡＷＳ_SECRET_ACCESS_KEY={TAG}"),
    ],
)


@pytest.mark.parametrize(
    "text",
    [
        "密码说明password是什么",
        "这个token的意思",
        "密码password=user_password",
        "这里的api_key，是用来登录的",
        "（password）是必填项",
        "说明：password：在设置里",
        "token：请参考下面的文档说明",
        "password：请在设置页面里修改",
        "填入api_key＝你的密钥即可",
        "用ｔｏｋｅｎ登录",
        "password：xxxxxx",
        "api_key：YOUR_API_KEY，然后保存",
        "第一步，password=$PASSWORD，第二步",
        "password：パスワードを入力してください",
        "password：비밀번호를입력하세요",
    ],
)
def test_cjk_prose_naming_a_key_stays(text: str) -> None:
    assert redact(text) == text


_ASCII_LABEL = named_cases(
    "test_an_ascii_label_reads_its_value_as_without_the_fold",
    ("text", "want"),
    [
        # Other punctuation inside a value on an ASCII label stays in the value.
        ("password=Zq8vLm2\u2014Kd9pRt4", f"password={TAG}"),
        ("password=Pa\u00a7ss1234Word", f"password={TAG}"),
        ("password=Pa\u00bfss1234Word", f"password={TAG}"),
        ("password=abc\u2019defghi done", f"password={TAG} done"),
        ("--password=Zq8vLm2\u2019Kd9pRt4", f"--password={TAG}"),
        # CJK punctuation does too when the label and separator are ASCII.
        ("password=abc\uff0cdef123", f"password={TAG}"),
        ("password=abcdefgh\u3000ijk", f"password={TAG}"),
        # A value is read as written: a full-width ``$`` or parenthesis is no code.
        ("password=\uff04Ab3dEf9hIjK2mN done", f"password={TAG} done"),
        ("password=pass\uff08word\uff09123", f"password={TAG}"),
        # A full-width quote, blank or ``=`` after an ASCII separator starts the value.
        ("password=\uff02Ab3dEf9hIjK2mN done", f"password={TAG} done"),
        ("password: \u3000Ab3dEf9hIjK2mN", f"password: {TAG}"),
        ("password=\uff1dAb3dEf9hIjK2mN", f"password={TAG}"),
        # A full-width quote does not close an ASCII-quoted value.
        ('password="abcdefgh\uff02ijk"', f'password="{TAG}"'),
        # A full-width letter glued before a CLI flag leaves the flag a key.
        ("\uff58--password=Ab3dEf9hIjK2mN", f"\uff58--password={TAG}"),
        # The character after an AWS secret is read as written.
        (
            f"aws_secret_access_key={SAMPLE_AWS_SECRET}\uff1dx",
            f"aws_secret_access_key={TAG}\uff1dx",
        ),
        # A full-width character glued before a CLI flag leaves the flag read as written.
        (f"\uff3f--password={PW}", f"\uff3f--password={TAG}"),
        (f"Options: \uff3f--password={PW}", f"Options: \uff3f--password={TAG}"),
        (f"\uff0d--password={PW}\uff0cabc", f"\uff0d--password={TAG}"),
    ],
)


# A full-width separator or label reads as its ASCII form, and a value on an ASCII
# label reads as written.
@pytest.mark.parametrize(
    ("text", "want"), [*_FULL_WIDTH_SEPARATOR, *_FULL_WIDTH_LABEL, *_ASCII_LABEL]
)
def test_a_labelled_value_is_read(text: str, want: str) -> None:
    assert redact(text) == want


@pytest.mark.parametrize(
    "text",
    [
        "password=\uff02Zq8vLm2,Kd9pRt4\uff02",
        "api_key=\uff02Zq8vLm2;Kd9pRt4\uff02 done",
        "--password=\uff02Zq8vLm2&Kd9pRt4\uff02",
    ],
)
def test_a_full_width_quoted_value_is_masked_past_a_separator(text: str) -> None:
    out = redact(text)
    assert "Zq8vLm2" not in out and "Kd9pRt4" not in out
    assert out.count(TAG) == 1
    r = StreamRedactor()
    assert "".join(r.feed(ch) for ch in text) + r.flush() == out


@pytest.mark.parametrize(
    "text",
    [
        "password=\uff02Zq8vLm2x token=Kd9pRt4abc\uff02",
        "说明：password=\uff02Zq8vLm2x token=Kd9pRt4abc\uff02",
    ],
)
def test_a_full_width_quoted_value_holding_another_label_is_masked_whole(text: str) -> None:
    out = redact(text)
    assert "Zq8vLm2x" not in out and "token=" not in out and "Kd9pRt4abc" not in out
    assert out.count(TAG) == 1
    r = StreamRedactor()
    assert "".join(r.feed(ch) for ch in text) + r.flush() == out


_WIDE_PW = "Ｚｑ８ｖＬｍ２Ｋｄ９ｐＲｔ４"
_WIDE_BASIC = "ＺＧＶｗｂＧ９５ＯｌｐｘＯＨＺＭｂＴＪＬＺＤｌｗＵｎＱ０"


# A header name, scheme or value in full-width forms reads as its ASCII form, in the
# whole text and in a stream alike; a placeholder and prose naming the header stay.
@pytest.mark.parametrize(
    ("text", "want"),
    [
        (f"Authorization: Bearer {_WIDE_PW}", f"Authorization: Bearer {TAG}"),
        (f"Authorization: Bearer abcd{_WIDE_PW}", f"Authorization: Bearer {TAG}"),
        (
            f"Ａｕｔｈｏｒｉｚａｔｉｏｎ：　Ｂｅａｒｅｒ　{_WIDE_PW}",
            f"Ａｕｔｈｏｒｉｚａｔｉｏｎ：　Ｂｅａｒｅｒ　{TAG}",
        ),
        (f"Ａｕｔｈｏｒｉｚａｔｉｏｎ: Bearer {PW}", f"Ａｕｔｈｏｒｉｚａｔｉｏｎ: Bearer {TAG}"),
        ('{"Authorization": "Bearer ' + _WIDE_PW + '"}', '{"Authorization": "Bearer ' + TAG + '"}'),
        (f"ｘ－ａｐｉ－ｋｅｙ：{_WIDE_PW}", f"ｘ－ａｐｉ－ｋｅｙ：{TAG}"),
        (
            f"日志：Authorization: Bearer {_WIDE_PW}，完成",
            f"日志：Authorization: Bearer {TAG}，完成",
        ),
        (f"Authorization: Basic {_WIDE_BASIC}", f"Authorization: Basic {TAG}"),
        (
            f'curl -H "Authorization: Bearer {_WIDE_PW}" https://example.invalid',
            f'curl -H "Authorization: Bearer {TAG}" https://example.invalid',
        ),
        (
            f"Ａｕｔｈｏｒｉｚａｔｉｏｎ: Bearer\n{_WIDE_PW}",
            f"Ａｕｔｈｏｒｉｚａｔｉｏｎ: Bearer\n{TAG}",
        ),
        ("Authorization: Bearer ＹＯＵＲ＿ＴＯＫＥＮ＿ＨＥＲＥ",) * 2,
        ("请在Authorization：Ｂｅａｒｅｒ 后面填写令牌，不要提交。",) * 2,
    ],
)
def test_a_full_width_header_is_read(text: str, want: str) -> None:
    assert redact(text) == want
    r = StreamRedactor()
    assert "".join(r.feed(ch) for ch in text) + r.flush() == want


# A blank run longer than the stream's look-behind between the header name and its
# scheme: a window that ends on the scheme waits, so the stream keeps the name.
@pytest.mark.parametrize("size", [1, 3, 7])
@pytest.mark.parametrize(
    ("name", "blank", "rest"),
    [
        ("Ａｕｔｈｏｒｉｚａｔｉｏｎ：", "　", f"Ｂｅａｒｅｒ　{_WIDE_PW}"),
        ("Ａｕｔｈｏｒｉｚａｔｉｏｎ:", " ", f"Bearer {PW}"),
        ("Authorization:", " ", f"Bearer {PW}"),
    ],
)
def test_a_long_gap_before_the_scheme_streams_as_the_whole_text(
    name: str, blank: str, rest: str, size: int
) -> None:
    text = name + blank * (CONTEXT + 6) + rest
    want = text[: -len(PW)] + TAG
    assert redact(text) == want
    for stream in (StreamRedactor(), StructuredStream()):
        chunks = (text[i : i + size] for i in range(0, len(text), size))
        assert "".join(stream.feed(c) for c in chunks) + stream.flush() == want


def _wide(text: str) -> str:
    return "".join(chr(ord(c) + 0xFEE0) if "!" <= c <= "~" else c for c in text)


def _bold(text: str) -> str:
    """Lowercase letters as math-bold small letters, which NFKC reads as ASCII."""
    return "".join(chr(0x1D41A + ord(c) - 97) if "a" <= c <= "z" else c for c in text)


_GITHUB_PAT = "github_pat_" + synth(22, seed=4) + "_" + synth(59, seed=5)
_STRIPE = "sk_live_" + synth(24, seed=6)
_GITLAB = "glpat-" + synth(20, seed=7)
_KEYS = [github_classic(), _GITHUB_PAT, SAMPLE_SLACK_BOT_TOKEN, _STRIPE, _GITLAB]


# A published token format in full-width or other compatibility characters reads as its
# ASCII spelling, in the whole text and in a stream alike: masked where that spelling is.
@pytest.mark.parametrize("size", [1, 3, 7, 64])
@pytest.mark.parametrize(
    ("text", "want"),
    [
        *((_wide(key), TAG) for key in _KEYS),
        *((f"令牌：{_wide(key)}，完成", f"令牌：{TAG}，完成") for key in _KEYS),
        (f"key {_STRIPE[:8]}{_wide(_STRIPE[8:])} end", f"key {TAG} end"),
        (f"key {_bold(_GITLAB)} end", f"key {TAG} end"),
    ],
)
def test_a_full_width_token_format_is_read(text: str, want: str, size: int) -> None:
    for key in _KEYS:
        assert redact(key) == TAG
    assert redact(text) == want
    # The credential plan's readings, NFKC among them, run in the production stream;
    # the table-level ``StructuredStream`` reads the text as written.
    stream = StreamRedactor()
    chunks = (text[i : i + size] for i in range(0, len(text), size))
    assert "".join(stream.feed(c) for c in chunks) + stream.flush() == want


# A placeholder or prose in full-width forms, and a run shorter than any token format,
# stay as written.
@pytest.mark.parametrize(
    "text",
    [
        _wide("YOUR_SLACK_TOKEN_HERE"),
        _wide("xoxb-") + "令牌",
        _wide("sk_live_") + "，请在设置页面里填写",
        "Ｈｅｌｌｏ　ｗｏｒｌｄ，ｔｈｉｓ　ｉｓ　ｐｒｏｓｅ。" * 20,
        _wide("glpat-abc"),
    ],
)
def test_full_width_prose_and_placeholders_stay(text: str) -> None:
    assert redact(text) == text
    r = StreamRedactor()
    assert "".join(r.feed(ch) for ch in text) + r.flush() == text


def test_the_nfkc_reading_folds_runs_as_short_as_the_shortest_token_format() -> None:
    from kiro_crew.security.redaction_structured.readings import _MIN_RUN

    def shortest(row) -> int:
        body = sum(
            min(map(len, p.literals)) if p.literals else min(p.lengths or (p.min,))
            for p in row.parts
        )
        return min(map(len, row.prefixes)) + body

    assert _MIN_RUN <= min(shortest(row) for row in TABLE.formats)


# A Cookie header or a command-line credential (``mysql -p``, ``docker login``, ``.netrc``)
# in full-width forms reads as its ASCII form: a value ends where its ASCII spelling ends,
# CJK text included, and a quoted value closes at its opening quote as written, or at a
# quote that folds to it when the longer value is not kept. A cookie that grants nothing
# stays.
@pytest.mark.parametrize(
    ("text", "want"),
    [
        (f"Cookie：sessionid={PW}", f"Cookie：sessionid={TAG}"),
        (
            f"Ｃｏｏｋｉｅ：　ｓｅｓｓｉｏｎｉｄ＝{_WIDE_PW}",
            f"Ｃｏｏｋｉｅ：　ｓｅｓｓｉｏｎｉｄ＝{TAG}",
        ),
        (f"Ｃｏｏｋｉｅ: sessionid={PW}", f"Ｃｏｏｋｉｅ: sessionid={TAG}"),
        (f"Set-Cookie：sessionid={PW}; Path=/", f"Set-Cookie：sessionid={TAG}; Path=/"),
        (f"你的Cookie：sessionid＝{PW}。请保管好", f"你的Cookie：sessionid＝{TAG}"),
        (
            f"ｍｙｓｑｌ　－ｕｒｏｏｔ　－ｐ{_WIDE_PW}　ａｐｐｄｂ",
            f"ｍｙｓｑｌ　－ｕｒｏｏｔ　－ｐ{TAG}　ａｐｐｄｂ",
        ),
        (f'ｍｙｓｑｌ　－ｐ"ab。cd{PW}"', f'ｍｙｓｑｌ　－ｐ"{TAG}"'),
        (f'ｍｙｓｑｌ　－ｐ"ab\uff02cd{PW}"', f'ｍｙｓｑｌ　－ｐ"{TAG}"'),
        (f'ｍｙｓｑｌ　－ｐ\uff02ab"cd{PW}\uff02', f"ｍｙｓｑｌ　－ｐ\uff02{TAG}\uff02"),
        (
            f'ｍｙｓｑｌ　－ｐ"{PW}\uff02 and more words here"',
            f'ｍｙｓｑｌ　－ｐ"{TAG}\uff02 and more words here"',
        ),
        (f"ｍｙｓｑｌ　－ｐ密{PW}", f"ｍｙｓｑｌ　－ｐ{TAG}"),
        (f"ｍｙｓｑｌ　－ｐ「{PW}」", f"ｍｙｓｑｌ　－ｐ{TAG}"),
        (f"ｍｙｓｑｌ　－ｐ{PW[:4]}。{PW[4:]}", f"ｍｙｓｑｌ　－ｐ{TAG}"),
        (f"ｍｙｓｑｌ　－ｐ密码。{PW}", f"ｍｙｓｑｌ　－ｐ{TAG}"),
        (f"Ｃｏｏｋｉｅ：ｓｅｓｓｉｏｎｉｄ＝密{PW}", f"Ｃｏｏｋｉｅ：ｓｅｓｓｉｏｎｉｄ＝{TAG}"),
        (
            f"Ｃｏｏｋｉｅ：ｓｅｓｓｉｏｎｉｄ＝用户。{PW}",
            f"Ｃｏｏｋｉｅ：ｓｅｓｓｉｏｎｉｄ＝{TAG}",
        ),
        (
            f"Ｃｏｏｋｉｅ：ｓｅｓｓｉｏｎｉｄ＝{PW[:4]}。{PW[4:]}",
            f"Ｃｏｏｋｉｅ：ｓｅｓｓｉｏｎｉｄ＝{TAG}",
        ),
        (
            f"ｄｏｃｋｅｒ　ｌｏｇｉｎ　－ｕ　ｍｅ　－ｐ　{_WIDE_PW}",
            f"ｄｏｃｋｅｒ　ｌｏｇｉｎ　－ｕ　ｍｅ　－ｐ　{TAG}",
        ),
        (
            f"ｍａｃｈｉｎｅ　ａｐｉ．ｅｘａｍｐｌｅ　ｌｏｇｉｎ　ｍｅ　ｐａｓｓｗｏｒｄ　{_WIDE_PW}",
            f"ｍａｃｈｉｎｅ　ａｐｉ．ｅｘａｍｐｌｅ　ｌｏｇｉｎ　ｍｅ　ｐａｓｓｗｏｒｄ　{TAG}",
        ),
        ("Ｃｏｏｋｉｅ：　ｔｈｅｍｅ＝ｄａｒｋ",) * 2,
        ("请在Ｃｏｏｋｉｅ：里填写会话值，不要提交。",) * 2,
        (
            "浏览器会把Cookie：sessionid＝用户登录后服务器下发的标识，用于保持会话状态。",
            f"浏览器会把Cookie：sessionid＝{TAG}，用于保持会话状态。",
        ),
        (
            "ｍｙｓｑｌ　－ｕ　ｒｏｏｔ　－ｐ密码不要写在命令行里",
            f"ｍｙｓｑｌ　－ｕ　ｒｏｏｔ　－ｐ{TAG}",
        ),
    ],
)
def test_a_full_width_cookie_or_command_line_credential_is_read(text: str, want: str) -> None:
    assert redact(text) == want
    r = StreamRedactor()
    assert "".join(r.feed(ch) for ch in text) + r.flush() == want


# Only an ASCII ``\"`` after an unquoted Cookie or command-line value is an escaped
# quote whose backslash stays, in the full-width reading too. A full-width backslash or
# quote (``＼＂``, ``＼"``, ``\＂``) escapes nothing as written: the mask ends where the
# fold ends the value, as before.
@pytest.mark.parametrize(
    ("text", "want"),
    [
        (f"Ｃｏｏｋｉｅ：sessionid={PW}＼＂ y", f"Ｃｏｏｋｉｅ：sessionid={TAG}＂ y"),
        (f'Ｃｏｏｋｉｅ：sessionid={PW}＼" y', f'Ｃｏｏｋｉｅ：sessionid={TAG}" y'),
        (f"Ｃｏｏｋｉｅ：sessionid={PW}\\＂ y", f"Ｃｏｏｋｉｅ：sessionid={TAG}＂ y"),
        (f"ｍｙｓｑｌ　－ｐ{PW}＼＂ y", f"ｍｙｓｑｌ　－ｐ{TAG}＂ y"),
        (
            f"ｄｏｃｋｅｒ　ｌｏｇｉｎ　－ｐ　{PW}＼＂ y",
            f"ｄｏｃｋｅｒ　ｌｏｇｉｎ　－ｐ　{TAG}＂ y",
        ),
        (
            f"ｍａｃｈｉｎｅ　ｈ　ｌｏｇｉｎ　ｕ　ｐａｓｓｗｏｒｄ　{PW}＼＂ y",
            f"ｍａｃｈｉｎｅ　ｈ　ｌｏｇｉｎ　ｕ　ｐａｓｓｗｏｒｄ　{TAG}＂ y",
        ),
        (f'Ｃｏｏｋｉｅ：sessionid={PW}\\" y', f'Ｃｏｏｋｉｅ：sessionid={TAG}\\" y'),
        (f'ｍｙｓｑｌ　－ｐ{PW}\\" y', f'ｍｙｓｑｌ　－ｐ{TAG}\\" y'),
    ],
)
def test_only_an_ascii_escaped_quote_keeps_its_backslash_in_the_full_width_reading(
    text: str, want: str
) -> None:
    assert redact(text) == want
    r = StreamRedactor()
    assert "".join(r.feed(ch) for ch in text) + r.flush() == want


# A full-width Cookie line longer than the stream's look-behind: the look-behind keeps
# the name, so a pair far down the line is read in a stream as in the whole text.
@pytest.mark.parametrize("size", [1, 7, 64])
@pytest.mark.parametrize(
    "name",
    ["Ｃｏｏｋｉｅ：　", "Cookie：", "Ｃｏｏｋｉｅ: "],
    ids=["wide", "wide-colon", "wide-name"],
)
def test_a_long_full_width_cookie_line_streams_as_the_whole_text(name: str, size: int) -> None:
    text = (
        name + "；".join(f"ｎ{i}＝ｖ{i}" for i in range(300)) + f"；ｓｅｓｓｉｏｎｉｄ＝{_WIDE_PW}"
    )
    want = text[: -len(_WIDE_PW)] + TAG
    assert len(text) > 2 * CONTEXT
    assert redact(text) == want
    for stream in (StreamRedactor(), StructuredStream()):
        chunks = (text[i : i + size] for i in range(0, len(text), size))
        assert "".join(stream.feed(c) for c in chunks) + stream.flush() == want


def _streamed(text: str, size: int) -> str:
    r = StreamRedactor()
    chunks = (text[i : i + size] for i in range(0, len(text), size))
    return "".join(r.feed(c) for c in chunks) + r.flush()


# A long Cookie line whose name has a full-width character next to it, which the stream
# reads past its look-behind: the stream masks the later session pair as the whole text.
@pytest.mark.parametrize("size", [1, 7, 64])
@pytest.mark.parametrize("name", ["Set－Cookie: ", "１Cookie: ", "ＨＴＴＰCookie: "])
def test_a_cookie_name_beside_a_full_width_character_streams_as_the_whole_text(
    name: str, size: int
) -> None:
    text = name + "a=1; " * 250 + f"sessionid={PW}"
    want = text[: -len(PW)] + TAG
    assert redact(text) == want
    assert _streamed(text, size) == want


# The same names before a full-width pair, or before a full-width separator the cut
# leaves behind: the stream keeps the character beside the name and the separator as
# written, so each reading finds a name and a pair only where the whole text does.
@pytest.mark.parametrize("size", [1, 7, 64])
@pytest.mark.parametrize("name", ["Set－Cookie: ", "１Cookie: ", "ＨＴＴＰCookie: "])
@pytest.mark.parametrize(
    "body",
    [
        "a=1; " * 250 + f"ｓｅｓｓｉｏｎｉｄ＝{_WIDE_PW}",
        "a=1；" + " " * 1500 + "sessionid=example-dashboard-label",
    ],
    ids=["wide-pair", "wide-separator"],
)
def test_a_full_width_pair_beside_such_a_name_streams_as_the_whole_text(
    name: str, body: str, size: int
) -> None:
    text = name + body
    assert _streamed(text, size) == redact(text)


# Cookie and Set-Cookie names, some full-width, on one line, the session pair (alone,
# or after another pair) past a blank run longer than the look-behind: the stream reads
# it from the name each reading of the whole text reads it from.
@pytest.mark.parametrize("size", [1, 7, 64])
@pytest.mark.parametrize("pair", ["", "a=b; "], ids=["first-pair", "later-pair"])
@pytest.mark.parametrize(
    "head",
    [
        "Ｃｏｏｋｉｅ：x=1 Set-Cookie:",
        "Ｃｏｏｋｉｅ：x=1 Ｓｅｔ－Ｃｏｏｋｉｅ：",
        "Set-Cookie:x=1 Ｃｏｏｋｉｅ：",
        "Cookie: a=1 Ｃｏｏｋｉｅ：",
        "Cookie: a=1 Ｃｏｏｋｉｅ：x=1 Set-Cookie:",
    ],
    ids=["wide-then-set", "wide-then-wide-set", "set-then-wide", "then-wide", "then-wide-set"],
)
def test_a_long_mixed_cookie_line_streams_as_the_whole_text(
    head: str, pair: str, size: int
) -> None:
    text = head + " " * 1500 + pair + f"sessionid={PW}"
    streamed = _streamed(text, size)
    assert PW not in streamed
    assert streamed == redact(text)


# A line the text as written and its full-width fold read different names on (each
# reading has its own last open name, or reads one header as another name): the stream
# reads the session pair from both.
@pytest.mark.parametrize("size", [1, 7, 64])
@pytest.mark.parametrize(
    "text",
    [
        "Set－Cookie: a=1; 说明Ｃｏｏｋｉｅ：b=2; " + "x=1; " * 300 + f"sessionid＝{PW}",
        "ＨＴＴＰCookie: a=1; 说明Ｃｏｏｋｉｅ：b=2; " + "x=1; " * 300 + f"sessionid＝{PW}",
        "１Cookie: a=1; 说明Ｃｏｏｋｉｅ：b=2; " + "x=1; " * 300 + f"sessionid＝{PW}",
        "Cookie：Set－Cookie: a=1; " + "x=1; " * 300 + f"ｓｅｓｓｉｏｎｉｄ＝{PW}",
        "Set－Cookie:" + " " * 1500 + f"ｓｅｓｓｉｏｎｉｄ＝{PW}",
    ],
    ids=["wide-hyphen", "wide-prefix", "wide-digit", "wide-colon", "one-header"],
)
def test_each_reading_reads_a_long_cookie_line_from_its_own_name(text: str, size: int) -> None:
    streamed = _streamed(text, size)
    assert PW not in streamed
    assert streamed == redact(text)


# A stream cut that lands right at such a name keeps the character before it, so the
# next window's full-width reading finds no name the whole text's does not.
@pytest.mark.parametrize("size", [1, 7, 64])
def test_a_cut_right_at_such_a_name_streams_as_the_whole_text(size: int) -> None:
    text = "１Cookie: " + "a=1; " * 202 + "bb=2; " + f"ｓｅｓｓｉｏｎｉｄ＝{_WIDE_PW}"
    assert _streamed(text, size) == redact(text)


# A cut inside a run of characters the full-width fold reads as one name (``ＸＣ|ｏｏｋｉｅ``,
# ``１C|ookie``, ``ＨＴＴＰC|ookie``): the stream keeps the run whole, so no reading finds a
# Cookie name the whole text lacks.
@pytest.mark.parametrize(
    "text",
    [
        "ＸＣｏｏｋｉｅ： xx a=1;" + "a=1; " * 205 + f"sessionid={PW}",
        "１Cookie＝a=1; " + "a=1; " * 250 + f"sessionid={PW}",
        "１Cookie：" + "a=1; " * 250 + f"sessionid={PW}",
        "ＨＴＴＰCookie：x=1; " + "a=1; " * 250 + f"sessionid={PW}",
    ],
)
@pytest.mark.parametrize("size", [1, 2, 3, 7])
def test_a_cut_inside_a_full_width_name_run_streams_as_the_whole_text(text: str, size: int) -> None:
    assert _streamed(text, size) == redact(text)


# A Cookie line with a later name that only its full-width reading finds: the stream
# reads the later pairs from the first name, as the whole text does.
@pytest.mark.parametrize("size", [1, 7, 64])
def test_a_cookie_line_with_a_later_full_width_name_streams_as_the_whole_text(size: int) -> None:
    text = "Cookie: a=1; 说明Cookie：b=2; " + "x=1; " * 300 + f"sessionid=値{PW}"
    want = text[: text.index("値")] + TAG
    assert redact(text) == want
    assert _streamed(text, size) == want


# A name with CJK text glued to it is no header, in the whole text and in a stream.
@pytest.mark.parametrize("size", [3, 64])
@pytest.mark.parametrize("name", ["Cookie头: sessionid=", "Authorization头: Bearer "])
def test_a_name_with_cjk_text_glued_to_it_is_not_a_header(name: str, size: int) -> None:
    text = "（示例）\n" + "x" * 2000 + "\n" + name + PW
    assert redact(text) == text
    assert _streamed(text, size) == text


# A full-width Cookie name with a zero-width character in it and a long zero-width run
# before its separator: the stream keeps the name as the whole text reads it.
@pytest.mark.parametrize("size", [1, 3, 64])
def test_a_full_width_cookie_name_past_an_ignorable_run_streams_as_the_whole_text(
    size: int,
) -> None:
    text = "Ｃｏｏｋ\u200bｉｅ" + "\u200b" * 5000 + f"：ｓｅｓｓｉｏｎｉｄ＝{_WIDE_PW}"
    want = text[: -len(_WIDE_PW)] + TAG
    assert redact(text) == want
    assert _streamed(text, size) == want


# The same name before a gap of zero-width characters and blanks longer than the
# look-behind: the stream masks the line from the name's end, as it masks the ASCII form.
@pytest.mark.parametrize("size", [1, 3, 64])
def test_a_full_width_cookie_name_past_a_long_mixed_gap_streams_as_its_ascii_form(
    size: int,
) -> None:
    text = "Ｃｏｏｋ\u200bｉｅ" + "\u200b\u3000 " * 350 + f":ｓｅｓｓｉｏｎｉｄ＝{_WIDE_PW}"
    ascii_form = "Cook\u200bie" + "\u200b  " * 350 + f":sessionid={PW}"
    assert redact(text) == text[: -len(_WIDE_PW)] + TAG
    assert _streamed(ascii_form, size) == "Cook\u200bie\u200b" + TAG
    assert _streamed(text, size) == "Ｃｏｏｋ\u200bｉｅ\u200b" + TAG


_LABEL_SHAPES = (
    "{k}={v}",
    "{k}: {v}",
    "{k} = {v}",
    "x; {k}={v}",
    "f({k}={v})",
    "--{f}={v}",
    "--{f} {v}",
    '{{"{k}": "{v}"}}',
    "<{k}>{v}</{k}>",
    "export {K}={v}",
    "aws configure set {k} {v}",
)
_LABELS = ("password", "api_key", "token", "secret", "aws_secret_access_key", "client_secret")
_INSERTS = (
    "\uff21",
    "\uff10",
    "\uff3f",
    "\u2019",
    "\u2014",
    "\u00a7",
    "\uff0c",
    "\u3000",
    "\uff02",
    "\uff04",
    "\u00e9",
    "\U0001f511",
    ",",
)
_BEFORE = (
    "",
    "",
    "\uff3f",
    "\uff0d",
    "\uff58",
    "\u5bc6\u7801",
    "\uff0c",
    "\u3000",
    "Options: \uff3f",
)
_VALUE_CHARS = "abcdefghijkmnpqrstuvwxyzABCDEFGHJKLMNPQRSTUVWXYZ23456789"


def _labelled_inputs(seed: int, count: int) -> list[str]:
    rnd = random.Random(seed)
    out = []
    for _ in range(count):
        label = rnd.choice(_LABELS)
        size = 40 if label == "aws_secret_access_key" else rnd.randint(8, 18)
        value = list(rnd.choice(_VALUE_CHARS) for _ in range(size))
        for _ in range(rnd.randint(0, 2)):
            value.insert(rnd.randint(0, len(value)), rnd.choice(_INSERTS))
        shape = rnd.choice(_LABEL_SHAPES)
        body = shape.format(k=label, K=label.upper(), f=label.replace("_", "-"), v="".join(value))
        out.append(rnd.choice(_BEFORE) + body + rnd.choice(("", " done", "\uff0c\u597d")))
    return out


def _as_written(text: str) -> list[tuple[int, int]]:
    """The value spans the known-key pass as written masks on its own."""
    rows = TABLE.known_keys
    found = known_key._scan(known_key._Reader(text, True), charsets.ascii_lower(text), rows)[0]
    return [(hit.start, hit.end) for _, hit in found]


def test_the_cjk_pass_only_adds_to_what_the_text_as_written_masks() -> None:
    masked = 0
    for text in _labelled_inputs(seed=42162, count=400):
        spans = _as_written(text)
        got = {
            (h.start, h.end) for h in known_key.detect_known_keys(text, TABLE.known_keys, True)[0]
        }
        assert set(spans) <= got, text
        merged = [(h.start, h.end) for h in redact_hits(text)[1] if h.tier == "secret"]
        for start, end in spans:
            assert any(s <= start and end <= e for s, e in merged), text
        out = redact(text)
        for start, end in spans:
            assert text[start:end] not in out, text
        masked += bool(spans)
    # The generator reaches the shapes the pass as written reads.
    assert masked >= 150


def test_the_full_width_fold_is_nfkc_one_character_for_one() -> None:
    wide = "".join(chr(c) for c in range(0xFF01, 0xFF5F)) + "\u3000"
    folded = charsets.fold_wide(wide)
    assert len(folded) == len(wide)
    assert all(unicodedata.normalize("NFKC", w) == a for w, a in zip(wide, folded, strict=True))
    assert charsets.fold_wide("密码：好") == "密码:好"


# The characters each fold changes, the ones it must leave, and wider text around them.
_FOLD_POOL = (
    [chr(c) for c in range(0x20, 0x7F)]
    + list("\u0130\u0131\u017f\u212a\u3000\uff01\uff21\uff41\uff5e\uff5f\u00e9\u00df\u0100")
    + list("\u5bc6\u7801\u597d\uff0c\uff1a\u200b\t\n%=")
)


def _mixed_texts(count: int) -> list[str]:
    rng = random.Random(46690)
    pool = _FOLD_POOL + [chr(rng.randrange(0x80, 0x30000)) for _ in range(200)]
    texts = ["", "ABC", "\u5bc6\u7801", "Ab\u5bc6\u0130\u7801\u017f\u212a\uff1d\uff3a\u3000z"]
    for _ in range(count):
        text = "".join(rng.choice(pool) for _ in range(rng.randrange(0, 60)))
        if rng.random() < 0.3:
            text += "QUtJQUlPU0ZPRE5ON0VYQU1QTEU" * rng.randrange(1, 3)
        texts.append(text)
    return texts


def test_the_folds_outside_ascii_match_their_per_character_tables() -> None:
    # ``ascii_lower`` and ``fold_wide`` skip ``str.translate`` on text outside ASCII
    # and each copy is the one the table gives, character for character.
    for text in _mixed_texts(3000):
        assert charsets.ascii_lower(text) == text.translate(charsets._ASCII_LOWER)
        assert charsets.fold_wide(text) == text.translate(charsets._WIDE_FOLD)


def _runs_by_split(text: str, alphabet: str, min_length: int) -> list[tuple[int, str]]:
    """The encoded runs as a plain split loop reads them: every byte outside
    *alphabet* blanked to ``\\0``, and the text split at each blank."""
    split = bytes(b if chr(b) in alphabet else 0 for b in range(256))
    runs, pos = [], 0
    for run in text.encode("latin-1", "replace").translate(split).split(b"\0"):
        if len(run) >= min_length:
            runs.append((pos, text[pos : pos + len(run)]))
        pos += len(run) + 1
    return runs


@pytest.mark.parametrize(
    ("split", "alphabet"),
    [
        (encoded._SPLIT, encoded._ALPHABET),
        (encoded._PERCENT_SPLIT, encoded._PERCENT_ALPHABET),
    ],
)
@pytest.mark.parametrize("min_length", [8, 20, 24])
def test_the_encoded_runs_outside_ascii_are_the_split_loop_s(
    split: bytes, alphabet: str, min_length: int
) -> None:
    for text in _mixed_texts(1000):
        assert list(encoded._runs(text, split, min_length)) == _runs_by_split(
            text, alphabet, min_length
        )


@pytest.mark.parametrize(
    ("ch", "breaks", "ends"),
    [
        ("好", True, True),
        ("，", True, True),
        ("：", True, True),
        ("ｐ", False, False),
        ("０", False, False),
        ("\u017f", False, False),
    ],
)
def test_a_full_width_letter_stays_inside_a_key_word_and_a_stream_word(
    ch: str, breaks: bool, ends: bool
) -> None:
    assert charsets.breaks_word(ch) is breaks
    assert ends_word(ch) is ends


@pytest.mark.parametrize(
    ("ch", "ends"),
    [
        ("a", False),
        ("7", False),
        (" ", True),
        ("\u3000", True),
        ("好", True),
        ("あ", True),
        ("\u00e9", True),
        ("ｐ", False),
        ("\U0001d41a", False),
        ("\u212a", False),
        ("\u200b", False),
        ("\u00ad", False),
    ],
    ids=[
        "ascii-letter",
        "ascii-digit",
        "blank",
        "ideographic-blank",
        "cjk-ideograph",
        "hiragana",
        "latin-accented",
        "full-width-letter",
        "math-bold-letter",
        "kelvin-sign",
        "zero-width-space",
        "soft-hyphen",
    ],
)
def test_which_characters_end_a_stream_word(ch: str, ends: bool) -> None:
    assert ends_word(ch) is ends


_LONG_RUN = 1024


@pytest.mark.parametrize("quote", ['"', "'"])
def test_the_stream_matches_batch_after_a_quoted_value_and_full_width_letters(
    quote: str,
) -> None:
    text = f"password={quote}{PW}{quote}" + "ｘ" * _LONG_RUN + " 完"
    r = StreamRedactor()
    out = "".join(r.feed(c) + r.release_at_boundary() for c in text) + r.flush()
    assert out == redact(text)


@pytest.mark.parametrize("size", [1, 2, 3, 5, 64])
def test_the_stream_matches_batch_for_cjk_labels(size: int) -> None:
    text = (
        f"密钥aws_secret_access_key={SAMPLE_AWS_SECRET}好\npassword：{PW}，"
        f"然后\nｐａｓｓｗｏｒｄ＝{PW}。完"
    )
    r = StreamRedactor()
    out = "".join(r.feed(text[i : i + size]) for i in range(0, len(text), size)) + r.flush()
    assert out == redact(text)
    assert SAMPLE_AWS_SECRET not in out and PW not in out


_WIDE_SLASH_CLOSER = f"<password>{PW}<\uff0fpassword>"


@pytest.mark.parametrize("size", [1, 2, 3])
def test_a_full_width_slash_closing_tag_value_is_masked_alike_in_stream_and_batch(
    size: int,
) -> None:
    text = _WIDE_SLASH_CLOSER
    out = redact(text)
    assert out == f"<password>{TAG}<\uff0fpassword>"
    r = StreamRedactor()
    assert "".join(r.feed(text[i : i + size]) for i in range(0, len(text), size)) + r.flush() == out


def test_a_full_width_slash_closing_tag_value_is_masked_in_a_stream_cut_after_the_value() -> None:
    text = _WIDE_SLASH_CLOSER
    cut = text.index(PW) + len(PW)
    # A stream cut inside that closer is held, so the closer goes out with the value.
    assert closer_end(text, cut) == len(text)
    r = StreamRedactor()
    assert r.feed(text[:cut]) + r.feed(text[cut:]) + r.flush() == f"<password>{TAG}<\uff0fpassword>"


def test_merging_the_cjk_pass_costs_linear_work() -> None:
    # Many labelled lines plus one full-width comma: both passes find a hit per line,
    # and the merge once compared every CJK hit with every hit as written.
    line = f"password={PW}\n"

    def build(n: int) -> str:
        return line * (n // len(line)) + "，"

    assert_linear_work(
        build, lambda text: known_key.detect_known_keys(text, TABLE.known_keys, True)
    )
