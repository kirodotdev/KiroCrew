"""A saved prompt written as UTF-16 with a byte-order mark reads like its UTF-8 twin.

Windows PowerShell 5.1's ``>`` and ``Out-File`` and Notepad's "Unicode" save
write UTF-16 with a mark. The Prompts page, the prompt editor and an ``@name``
mention each decode the file's bytes themselves; these tests drive the real
readers with LE and BE files (LF and CRLF) next to a UTF-8 twin.
"""

from __future__ import annotations

import asyncio
import codecs
import json

import pytest
from prompts_helpers import _isolate_home  # noqa: F401
from prompts_helpers import _no_turn_tail  # noqa: F401
from prompts_helpers import mock_sel_fixture  # noqa: F401
from prompts_helpers import _Slot, _State, _write_request

from kiro_crew.dashboard.chat import _expand_prompt_mention
from kiro_crew.dashboard.handlers import (
    _extract_sop_description,
    _list_aim_prompts,
    api_prompt_detail,
)

TEXT = "---\ndescription: Review a pull request\n---\n# Body heading\nCheck the diff.\n"

# name -> bytes on disk; every entry decodes to TEXT (or its CRLF form).
UTF16 = {
    "le": codecs.BOM_UTF16_LE + TEXT.encode("utf-16-le"),
    "be": codecs.BOM_UTF16_BE + TEXT.encode("utf-16-be"),
    "lecrlf": codecs.BOM_UTF16_LE + TEXT.replace("\n", "\r\n").encode("utf-16-le"),
}


def _write_all(d):
    d.mkdir(parents=True, exist_ok=True)
    (d / "utf8.md").write_bytes(TEXT.encode("utf-8"))
    (d / "utf8crlf.md").write_bytes(TEXT.replace("\n", "\r\n").encode("utf-8"))
    for name, raw in UTF16.items():
        (d / f"{name}.md").write_bytes(raw)
    return d


def test_package_sop_description(tmp_path):
    for name, raw in UTF16.items():
        p = tmp_path / f"{name}.sop.md"
        p.write_bytes(raw)
        assert _extract_sop_description(p) == "Review a pull request", name


@pytest.mark.parametrize("where", ["global", "local"])
def test_prompts_page_lists_the_description(tmp_path, where):
    proj = tmp_path / "proj"
    if where == "global":
        _write_all(tmp_path / ".kiro" / "prompts")
    else:
        _write_all(proj / ".kiro" / "prompts")
    rows = {r["name"]: r["description"] for r in _list_aim_prompts(proj) if r["source"] == where}
    assert rows == dict.fromkeys([*UTF16, "utf8", "utf8crlf"], "Review a pull request")


def test_editor_shows_the_description_and_is_still_not_an_edit_base(tmp_path, mock_sel):
    _write_all(tmp_path / ".kiro" / "prompts")
    for name in UTF16:
        resp = asyncio.run(api_prompt_detail(_write_request("GET", name, scope="global")))
        body = json.loads(resp.body)
        assert resp.status == 200, name
        assert body["description"] == "Review a pull request", name
        # The content copy is not a faithful copy of these bytes, so a save
        # from it must stay impossible.
        assert body["lossy"] is True and body["hash"] == "", name
    twin = json.loads(
        asyncio.run(api_prompt_detail(_write_request("GET", "utf8", scope="global"))).body
    )
    assert twin["lossy"] is False and twin["hash"] != ""


def test_undecodable_utf16_has_no_description_and_is_not_an_edit_base(tmp_path, mock_sel):
    d = tmp_path / ".kiro" / "prompts"
    d.mkdir(parents=True)
    # A lone high surrogate after the mark: strict UTF-16 refuses it.
    (d / "bad.md").write_bytes(codecs.BOM_UTF16_LE + "# Hi".encode("utf-16-le") + b"\x00\xd8")
    assert _extract_sop_description(d / "bad.md") == ""
    body = json.loads(
        asyncio.run(api_prompt_detail(_write_request("GET", "bad", scope="global"))).body
    )
    assert (body["description"], body["lossy"], body["hash"]) == ("", True, "")


def test_mention_splices_the_same_text_as_the_utf8_twin(tmp_path):
    _write_all(tmp_path / ".kiro" / "prompts")
    twin, status = _expand_prompt_mention("@utf8 now", _State(), _Slot())
    assert status == "ok" and "Check the diff." in twin
    crlf_twin, _ = _expand_prompt_mention("@utf8crlf now", _State(), _Slot())
    for name, expected in (("le", twin), ("be", twin), ("lecrlf", crlf_twin)):
        msg, status = _expand_prompt_mention(f"@{name} now", _State(), _Slot())
        assert (msg, status) == (expected, "ok"), name


def test_a_utf32_le_prompt_still_decodes_as_utf8(tmp_path, mock_sel):
    # Its mark opens with the UTF-16 LE one; it keeps the UTF-8 reading it had.
    d = tmp_path / ".kiro" / "prompts"
    d.mkdir(parents=True)
    (d / "wide.md").write_bytes(codecs.BOM_UTF32_LE + TEXT.encode("utf-32-le"))
    msg, status = _expand_prompt_mention("@wide", _State(), _Slot())
    assert status == "ok"
    assert msg.startswith("Execute the following instructions:\n\n\ufffd\ufffd\x00\x00-")
    body = json.loads(
        asyncio.run(api_prompt_detail(_write_request("GET", "wide", scope="global"))).body
    )
    assert (body["description"], body["lossy"], body["hash"]) == ("", True, "")
