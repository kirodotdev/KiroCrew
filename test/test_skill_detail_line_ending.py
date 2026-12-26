"""Pins ``eol`` on ``GET /api/skills/{name}``: the line ending SKILL.md has on disk.

The detail read hands the editor newline-folded text, so without ``eol`` the
editor cannot tell a CRLF file from an LF one, and a save of one changed field
rewrote every line of a CRLF file as LF.
"""

from __future__ import annotations

import hashlib
import json
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

import kiro_crew.dashboard.handlers.prompts as prompts_mod
from kiro_crew.skills import SkillsLoader


@pytest.fixture(autouse=True)
def _owner(_floor_monkeypatch):
    """Run as the dashboard owner; the owner gate is covered in test_skill_write_guard.py."""
    _floor_monkeypatch.setattr(
        prompts_mod, "is_owner_dashboard_request", lambda _request: True, raising=False
    )


@pytest.fixture(autouse=True)
def _sel(_floor_monkeypatch) -> MagicMock:
    m = MagicMock()
    _floor_monkeypatch.setattr(prompts_mod, "_sel", lambda: m)
    return m


@pytest.fixture()
def loader(tmp_path, _floor_monkeypatch) -> SkillsLoader:
    (tmp_path / "skills").mkdir()
    skills = SkillsLoader(skills_path=tmp_path / "skills", install_builtins=False)
    _floor_monkeypatch.setattr(prompts_mod, "_get_skills", lambda _state: skills)
    return skills


class _FakeRequest:
    """The slice of ``web.Request`` the detail handler reads."""

    def __init__(self, method: str, body: dict | None = None) -> None:
        self.method = method
        self.match_info = {"name": "demo"}
        self.app = {"state": SimpleNamespace(context_builder=None)}
        self.headers: dict = {}
        self.cookies: dict = {}
        self.query: dict = {}
        self._body = body or {}

    async def json(self) -> dict:
        return self._body


def _write(loader: SkillsLoader, data: bytes) -> None:
    (loader._dir / "demo").mkdir()
    (loader._dir / "demo" / "SKILL.md").write_bytes(data)


CRLF = b"---\r\nname: demo\r\ndescription: old text\r\n---\r\n\r\n# Demo\r\n"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("data", "eol"),
    [
        (CRLF, "crlf"),
        (CRLF.replace(b"\r\n", b"\n"), "lf"),
        (b"---\r\nname: demo\n---\r\n\r\n# Demo\r\n", "lf"),
        (b"---\rname: demo\r\n---\r\n# Demo\r\n", "lf"),
    ],
    ids=["crlf", "lf", "mixed", "lone-cr"],
)
async def test_detail_reports_the_ending_on_disk(loader, data, eol):
    _write(loader, data)
    resp = await prompts_mod.api_skill_detail(_FakeRequest("GET"))
    assert resp.status == 200
    body = json.loads(resp.body)
    assert body["eol"] == eol
    assert "\r" not in body["content"]


@pytest.mark.asyncio
async def test_a_crlf_save_keeps_crlf_and_the_next_read_still_says_so(loader):
    _write(loader, CRLF)
    read = json.loads((await prompts_mod.api_skill_detail(_FakeRequest("GET"))).body)
    saved = read["content"].replace("old text", "new text").replace("\n", "\r\n")
    resp = await prompts_mod.api_skill_detail(
        _FakeRequest("PUT", {"content": saved, "base_hash": read["hash"]})
    )
    assert resp.status == 200
    assert (loader._dir / "demo" / "SKILL.md").read_bytes() == CRLF.replace(
        b"old text", b"new text"
    )
    again = json.loads((await prompts_mod.api_skill_detail(_FakeRequest("GET"))).body)
    assert again["eol"] == "crlf"
    assert again["hash"] == hashlib.sha256(again["content"].encode("utf-8")).hexdigest()
