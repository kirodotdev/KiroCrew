"""``GET /api/skills/{name}`` reports an all-CRLF file so an editor can keep it CRLF.

``content`` is newline-folded for every reader, so the editor never saw the
file's own ending and saved LF. ``eol`` carries it; ``hash`` stays over the
folded text, which is what a PUT's ``base_hash`` is compared against.
"""

from __future__ import annotations

import hashlib
import json
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

import kiro_crew.dashboard.handlers.prompts as prompts_mod
from kiro_crew.skills import SkillsLoader


@pytest.fixture()
def loader(tmp_path, _floor_monkeypatch) -> SkillsLoader:
    (tmp_path / "skills").mkdir()
    skills = SkillsLoader(skills_path=tmp_path / "skills", install_builtins=False)
    _floor_monkeypatch.setattr(prompts_mod, "_get_skills", lambda _state: skills)
    _floor_monkeypatch.setattr(prompts_mod, "_sel", lambda: MagicMock())
    return skills


class _FakeRequest:
    def __init__(self, name: str, method: str = "GET") -> None:
        self.method = method
        self.match_info = {"name": name}
        self.app = {"state": SimpleNamespace(context_builder=None)}
        self.headers: dict = {}
        self.cookies: dict = {}
        self.query: dict = {}


def _write(loader: SkillsLoader, name: str, raw: bytes) -> None:
    d = loader._dir / name
    d.mkdir(parents=True)
    (d / "SKILL.md").write_bytes(raw)


async def _get(name: str) -> dict:
    resp = await prompts_mod.api_skill_detail(_FakeRequest(name))
    assert resp.status == 200
    return json.loads(resp.body)


@pytest.mark.asyncio
async def test_an_all_crlf_file_reports_its_ending_and_a_folded_hash(loader):
    _write(loader, "crlf", b"---\r\nname: crlf\r\n---\r\n\r\n# Body\r\n")
    body = await _get("crlf")
    assert body["eol"] == "\r\n"
    assert body["content"] == "---\nname: crlf\n---\n\n# Body\n"
    assert body["hash"] == hashlib.sha256(body["content"].encode()).hexdigest()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "raw",
    [b"---\nname: x\n---\n# Body\n", b"---\r\nname: x\r\n---\n# Body\r\n", b"no newline"],
    ids=["lf", "mixed", "single-line"],
)
async def test_any_other_file_carries_no_eol(loader, raw):
    _write(loader, "x", raw)
    assert "eol" not in await _get("x")


@pytest.mark.asyncio
async def test_a_crlf_skill_saved_back_with_crlf_keeps_it_on_disk(loader, _floor_monkeypatch):
    _floor_monkeypatch.setattr(
        prompts_mod, "is_owner_dashboard_request", lambda _r: True, raising=False
    )
    _write(loader, "crlf", b"---\r\nname: crlf\r\n---\r\n\r\n# Body\r\n")
    base = await _get("crlf")

    class _Put(_FakeRequest):
        def __init__(self, name: str) -> None:
            super().__init__(name, "PUT")

        async def json(self) -> dict:
            return {
                "content": "---\r\nname: crlf\r\n---\r\n\r\n# New\r\n",
                "base_hash": base["hash"],
            }

    resp = await prompts_mod.api_skill_detail(_Put("crlf"))
    assert resp.status == 200
    assert (
        loader._dir / "crlf" / "SKILL.md"
    ).read_bytes() == b"---\r\nname: crlf\r\n---\r\n\r\n# New\r\n"
