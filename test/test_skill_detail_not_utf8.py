"""A SKILL.md that is not UTF-8 text answers ``/api/skills/{name}``'s coded 404.

Windows PowerShell 5.1 saves UTF-16 for ``>``, and the strict detail read raised
``UnicodeDecodeError``, which reached the client as an uncoded 500 with no repair.
A GET, and a PUT with ``base_hash``, now answer the 404 ``skill_not_found`` a skill
the loader cannot read gets, naming the repair the prompt routes give; the PUT
writes nothing.
"""

from __future__ import annotations

import json
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

import kiro_crew.dashboard.handlers.prompts as prompts_mod
from kiro_crew.skills import SkillsLoader

_UTF16 = "---\nname: demo\ndescription: d\n---\n\n# Demo\n".encode("utf-16")


@pytest.fixture(autouse=True)
def _owner(_floor_monkeypatch):
    """Run as the dashboard owner; the owner gate is covered in test_skill_write_guard.py."""
    _floor_monkeypatch.setattr(
        prompts_mod, "is_owner_dashboard_request", lambda _request: True, raising=False
    )


@pytest.fixture(autouse=True)
def sel(_floor_monkeypatch) -> MagicMock:
    m = MagicMock()
    _floor_monkeypatch.setattr(prompts_mod, "_sel", lambda: m)
    return m


@pytest.fixture()
def loader(tmp_path, _floor_monkeypatch) -> SkillsLoader:
    (tmp_path / "skills" / "demo").mkdir(parents=True)
    (tmp_path / "skills" / "demo" / "SKILL.md").write_bytes(_UTF16)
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


@pytest.mark.asyncio
async def test_a_utf16_skill_read_is_a_coded_404_naming_the_repair(loader):
    resp = await prompts_mod.api_skill_detail(_FakeRequest("GET"))
    assert resp.status == 404
    assert json.loads(resp.body) == {
        "error": "SKILL.md cannot be read: it is saved as UTF-16; re-save it as UTF-8",
        "code": "skill_not_found",
    }


@pytest.mark.asyncio
async def test_a_skill_that_is_not_utf8_without_a_mark_names_the_repair(loader):
    (loader._dir / "demo" / "SKILL.md").write_bytes(b"---\nname: demo\n---\n\ncaf\xe9\n")
    resp = await prompts_mod.api_skill_detail(_FakeRequest("GET"))
    assert resp.status == 404
    assert json.loads(resp.body)["error"] == (
        "SKILL.md cannot be read: it is not UTF-8 text; re-save it as UTF-8"
    )


@pytest.mark.asyncio
async def test_an_edit_based_on_a_utf16_skill_is_the_coded_404_and_writes_nothing(loader, sel):
    resp = await prompts_mod.api_skill_detail(
        _FakeRequest("PUT", {"content": "new", "base_hash": "0" * 64})
    )
    assert resp.status == 404
    assert json.loads(resp.body) == {
        "error": "SKILL.md cannot be read: it is saved as UTF-16; re-save it as UTF-8",
        "code": "skill_not_found",
    }
    assert (loader._dir / "demo" / "SKILL.md").read_bytes() == _UTF16
    (call,) = sel.log_tool_invocation.call_args_list
    assert (call.kwargs["tool_name"], call.kwargs["outcome"]) == ("api_skill_update", "rejected")
