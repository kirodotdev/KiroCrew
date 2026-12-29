"""``kirocrew config set --file`` reads a file the way Windows PowerShell 5.1 saves it.

``Set-Content -Encoding UTF8`` writes UTF-8 with a byte-order mark, and a ``>``
redirect writes UTF-16LE with one. The loader drops one UTF-8 mark from
``config.json``, so ``--file`` takes such a file too; a UTF-16 file, or a UTF-32
one with a mark, is refused naming its encoding rather than with the decoder's
message.

Every test writes under a temp data home; none touches ``~/.kiro/crew``.
"""

from __future__ import annotations

import argparse
import codecs
import json
from pathlib import Path
from unittest.mock import patch

import pytest

from kiro_crew.cli_config import _config_cmd

#: The document each test saves, in the encoding under test.
DOCUMENT = '{"timezone": "UTC"}'


def _set_file(home: Path, path: Path, *, local: bool = False) -> None:
    args = argparse.Namespace(
        config_action="set", key=None, value=None, value_base64=None, file=str(path), local=local
    )
    with (
        patch("kiro_crew.cli_config.config_path", return_value=home / "config.json"),
        patch("kiro_crew.cli_config.config_local_path", return_value=home / "config.local.json"),
        patch("kiro_crew.config.loader.config_path", return_value=home / "config.json"),
        patch("kiro_crew.config.loader.config_dir", return_value=home),
        patch("kiro_crew.cli_config.sel"),
    ):
        _config_cmd(args)


def _refused(home: Path, path: Path, capsys: pytest.CaptureFixture[str]) -> str:
    with pytest.raises(SystemExit) as exc:
        _set_file(home, path)
    assert exc.value.code == 1
    assert not (home / "config.json").exists()
    return capsys.readouterr().err


@pytest.fixture
def home(tmp_path: Path) -> Path:
    d = tmp_path / "crew"
    d.mkdir()
    return d


@pytest.mark.parametrize("local", [False, True])
def test_a_utf8_file_with_a_byte_order_mark_loads(home, capsys, local):
    source = home / "setcontent.json"
    source.write_bytes(codecs.BOM_UTF8 + DOCUMENT.encode("utf-8"))
    _set_file(home, source, local=local)
    assert "✅" in capsys.readouterr().out
    written = home / ("config.local.json" if local else "config.json")
    assert json.loads(written.read_text(encoding="utf-8"))["timezone"] == "UTC"
    assert not written.read_bytes().startswith(codecs.BOM_UTF8)


@pytest.mark.parametrize(
    ("raw", "family"),
    [
        (codecs.BOM_UTF16_LE + DOCUMENT.encode("utf-16-le"), "UTF-16"),  # a ``>`` redirect
        (codecs.BOM_UTF16_BE + DOCUMENT.encode("utf-16-be"), "UTF-16"),
        (DOCUMENT.encode("utf-16-le"), "UTF-16"),  # no mark, ASCII text: decodes as UTF-8
        (DOCUMENT.encode("utf-16-be"), "UTF-16"),
        ('{"timezone": "Europe/Zürich"}'.encode("utf-16-le"), "UTF-16"),  # no mark, ü
        (codecs.BOM_UTF32_LE + DOCUMENT.encode("utf-32-le"), "UTF-32"),
    ],
    ids=[
        "utf16le-mark",
        "utf16be-mark",
        "utf16le-ascii",
        "utf16be-ascii",
        "utf16le-non-ascii",
        "utf32le-mark",
    ],
)
def test_a_wide_file_is_refused_naming_its_encoding(home, capsys, raw, family):
    source = home / "redirect.json"
    source.write_bytes(raw)
    err = _refused(home, source, capsys)
    assert f"{source.resolve()}: it is saved as {family}; re-save it as UTF-8" in err
    assert "codec" not in err


def test_the_wide_file_refusal_names_the_resolved_path(home, capsys):
    source = home / "redirect.json"
    source.write_bytes(codecs.BOM_UTF16_LE + DOCUMENT.encode("utf-16-le"))
    (home / "sub").mkdir()
    typed = home / "sub" / ".." / "redirect.json"
    err = _refused(home, typed, capsys)
    assert f"{source.resolve()}: it is saved as UTF-16; re-save it as UTF-8" in err
    assert str(typed) not in err


@pytest.mark.parametrize(
    ("raw", "message"),
    [
        (b'{"timezone": ', "Invalid JSON: Expecting value"),
        ('{"timezone": "café"}'.encode("cp1252"), "Invalid JSON: 'utf-8' codec can't decode"),
        # UTF-32 with no mark decodes as UTF-8, NULs and all, and is not named.
        (DOCUMENT.encode("utf-32-le"), "Invalid JSON: Expecting property name"),
        (DOCUMENT.encode("utf-32-be"), "Invalid JSON: Expecting value"),
    ],
    ids=["truncated", "cp1252", "utf32le-no-mark", "utf32be-no-mark"],
)
def test_other_unreadable_files_keep_the_invalid_json_message(home, capsys, raw, message):
    source = home / "broken.json"
    source.write_bytes(raw)
    err = _refused(home, source, capsys)
    assert message in err
    assert "re-save" not in err
