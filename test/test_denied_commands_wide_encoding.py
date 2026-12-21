"""A deny-rules file saved as UTF-16 or UTF-32 loads the rules its UTF-8 copy loads.

Windows PowerShell 5.1 writes UTF-16 with a byte-order mark for ``Out-File``, ``>``
and ``Set-Content -Encoding Unicode``. The three readers of
``denied_commands.json`` (the gate's ``load_denied_commands_state``, and the
Settings page's ``_read_denied_data`` and ``_read_denied_strict``) decode the
encoding ``json.loads`` picks for undecoded bytes, strictly: every encoding of
one text loads one state, and bytes that are not text in the encoding their
first bytes name are unusable at each reader.
"""

from __future__ import annotations

import asyncio
import codecs
import json
import logging
from pathlib import Path

import pytest

from kiro_crew import atomic_write, hooks, platform_compat
from kiro_crew.config import loosening_provenance
from kiro_crew.dashboard.handlers import security as security_mod

_STATE = {
    "enabled_ids": ["example-built-in-rule"],
    "disable_all": False,
    "disabled_ids": [],
    # Non-ASCII, and one character outside the BMP (a surrogate pair in UTF-16).
    "user_added": [
        {"id": "fx-user-1", "pattern": "danger", "enabled": True, "note": "caf\u00e9 \U0001f600"}
    ],
    "scope": {"fx-user-1": "normal"},
}
# CRLF line ends, as a Windows writer leaves them.
_TEXT = json.dumps(_STATE, indent=2, ensure_ascii=False).replace("\n", "\r\n") + "\r\n"

#: Every encoding of the same text that must load the same state.
_SAME_TEXT = {
    "utf8": _TEXT.encode("utf-8"),
    "utf8_bom": codecs.BOM_UTF8 + _TEXT.encode("utf-8"),
    "utf16_le_bom": codecs.BOM_UTF16_LE + _TEXT.encode("utf-16-le"),
    "utf16_be_bom": codecs.BOM_UTF16_BE + _TEXT.encode("utf-16-be"),
    "utf32_le_bom": codecs.BOM_UTF32_LE + _TEXT.encode("utf-32-le"),
    "utf32_be_bom": codecs.BOM_UTF32_BE + _TEXT.encode("utf-32-be"),
    # No mark: ``json.loads`` reads these from the NUL pattern of the first bytes.
    "utf16_le_no_bom": _TEXT.encode("utf-16-le"),
    "utf16_be_no_bom": _TEXT.encode("utf-16-be"),
    "utf32_le_no_bom": _TEXT.encode("utf-32-le"),
    "utf32_be_no_bom": _TEXT.encode("utf-32-be"),
}

#: Bytes no reader can use: not text in the encoding their first bytes name, or
#: text that is not a JSON object.
_UNUSABLE = {
    "garbage": bytes([0x80, 0x9C, 0xC3, 0x28, 0xFE, 0x01, 0xF5]),
    "latin1": '{"user_added": [], "note": "caf\u00e9"}'.encode("latin-1"),
    "utf8_lone_surrogate": b'{"note": "\xed\xa0\x80"}',
    "utf8_double_bom": codecs.BOM_UTF8 + codecs.BOM_UTF8 + _TEXT.encode("utf-8"),
    "utf16_odd_length": codecs.BOM_UTF16_LE + _TEXT.encode("utf-16-le")[:-1],
    "utf16_lone_surrogate": codecs.BOM_UTF16_LE + b"{\x00\x00\xd8}\x00",
    "utf16_garbage_after_mark": codecs.BOM_UTF16_BE + bytes([0xDC, 0x00, 0xDC, 0x00, 0x7B]),
    "utf32_out_of_range": codecs.BOM_UTF32_LE + b"\xff\xff\xff\x7f",
    "utf16_not_json": codecs.BOM_UTF16_LE + "{not json".encode("utf-16-le"),
    "utf16_list_root": codecs.BOM_UTF16_LE + "[1, 2]".encode("utf-16-le"),
    "utf16_mark_only": codecs.BOM_UTF16_LE,
    "empty": b"",
}


@pytest.fixture
def keystone(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv("KIROCREW_HOME", str(tmp_path))
    return tmp_path / "denied_commands.json"


@pytest.mark.parametrize("raw", _SAME_TEXT.values(), ids=_SAME_TEXT.keys())
class TestEveryEncodingOfTheSameTextLoadsTheSameState:
    def test_the_gate_loads_it(
        self, keystone: Path, raw: bytes, caplog: pytest.LogCaptureFixture
    ) -> None:
        keystone.write_bytes(raw)
        with caplog.at_level(logging.WARNING):
            assert hooks._read_denied_commands_state() == (_STATE, True)
        assert not [r for r in caplog.records if "denied_commands.json" in r.getMessage()]

    def test_the_gate_config_matches_the_utf8_copy(self, keystone: Path, raw: bytes) -> None:
        keystone.write_bytes(_SAME_TEXT["utf8"])
        from_utf8 = hooks.hooks_config_from_config_dict({})
        assert [rule.id for rule in from_utf8.denied_commands_user_added] == ["fx-user-1"]

        keystone.write_bytes(raw)
        assert hooks.hooks_config_from_config_dict({}) == from_utf8

    def test_the_settings_page_shows_it(self, keystone: Path, raw: bytes) -> None:
        keystone.write_bytes(raw)
        assert security_mod._read_denied_data() == _STATE

    def test_a_settings_save_reads_it(self, keystone: Path, raw: bytes) -> None:
        keystone.write_bytes(raw)
        assert security_mod._read_denied_strict() == _STATE

    def test_a_settings_save_keeps_its_rules_and_writes_utf8(
        self, keystone: Path, raw: bytes
    ) -> None:
        keystone.write_bytes(raw)

        asyncio.run(security_mod._write_denied_state(lambda d: d.update({"disable_all": True})))

        assert json.loads(keystone.read_bytes().decode("utf-8")) == {**_STATE, "disable_all": True}

    def test_the_gate_keeps_its_rules_when_a_later_read_raises(
        self, keystone: Path, raw: bytes, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        keystone.write_bytes(raw)
        assert hooks.load_denied_commands_state() == _STATE
        real = loosening_provenance._read_regular

        def _refuse(target: Path) -> bytes:
            if Path(target).resolve() == keystone.resolve():
                raise PermissionError(13, "being used by another process", str(target))
            return real(target)

        monkeypatch.setattr(platform_compat, "IS_WINDOWS", True)
        monkeypatch.setattr(atomic_write, "_REPLACE_BACKOFF_SECONDS", 0)
        monkeypatch.setattr(loosening_provenance, "_read_regular", _refuse)

        served, read = hooks._read_denied_commands_state()
        assert read is False
        assert served["user_added"] == _STATE["user_added"]
        assert served["enabled_ids"] == _STATE["enabled_ids"]
        assert served["scope"] == _STATE["scope"]


@pytest.mark.parametrize("name", ["utf16_le_bom", "utf32_be_bom"])
def test_a_sealed_file_rewritten_in_a_wide_encoding_reads_as_the_endorsed_copy(
    keystone: Path, name: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Where the sandbox seals the file, the bytes on disk that differ from the
    gateway-endorsed copy are not the ones a reader parses, whatever their encoding."""
    monkeypatch.setattr(loosening_provenance, "enforcement_active", lambda: True)
    endorsed = {"user_added": [{"id": "fx-user-0", "pattern": "kept", "enabled": True}]}
    loosening_provenance.record(
        "denied_commands.json", json.dumps(endorsed).encode("utf-8"), strict=True
    )
    keystone.write_bytes(_SAME_TEXT[name])

    assert hooks.load_denied_commands_state() == endorsed
    assert security_mod._read_denied_data() == endorsed
    assert security_mod._read_denied_strict() == endorsed


@pytest.mark.parametrize("raw", _UNUSABLE.values(), ids=_UNUSABLE.keys())
class TestBytesNoReaderCanUseStayUnusable:
    def test_the_gate_reads_no_rules_and_says_so(
        self, keystone: Path, raw: bytes, caplog: pytest.LogCaptureFixture
    ) -> None:
        keystone.write_bytes(raw)
        with caplog.at_level(logging.WARNING):
            assert hooks._read_denied_commands_state() == ({}, True)
        warnings = [r for r in caplog.records if r.levelno == logging.WARNING]
        assert any("denied_commands.json" in r.getMessage() for r in warnings)

    def test_the_settings_page_shows_no_rules(self, keystone: Path, raw: bytes) -> None:
        keystone.write_bytes(raw)
        assert security_mod._read_denied_data() == {}

    def test_a_settings_save_is_refused_and_the_file_is_kept(
        self, keystone: Path, raw: bytes
    ) -> None:
        keystone.write_bytes(raw)
        with pytest.raises(security_mod.ConfigCorruptError):
            security_mod._read_denied_strict()
        with pytest.raises(security_mod.ConfigCorruptError):
            asyncio.run(security_mod._write_denied_state(lambda d: d.update({"disable_all": True})))
        assert keystone.read_bytes() == raw


@pytest.mark.parametrize(
    ("name", "family"),
    [
        ("utf16_odd_length", "UTF-16"),
        ("utf16_lone_surrogate", "UTF-16"),
        ("utf32_out_of_range", "UTF-32"),
        ("garbage", "not UTF-8 text"),
    ],
)
def test_a_refused_save_names_the_encoding_not_the_codec(
    keystone: Path, name: str, family: str
) -> None:
    keystone.write_bytes(_UNUSABLE[name])
    with pytest.raises(security_mod.ConfigCorruptError) as refused:
        security_mod._read_denied_strict()
    assert family in str(refused.value)
    assert "codec" not in str(refused.value)
