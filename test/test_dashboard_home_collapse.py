"""The dashboard shows a path under a linked home as ``~/...``, whichever spelling it carries.

A home reached through a link has two spellings, ``Path.home()`` and its resolved
form, and the resolved one can contain the other, as ``/srv/home/alice`` contains
``/home/alice``. The Steering tab's paths and the skill tree's ``root`` collapse
either spelling, and only as the path's leading folders.
"""

from __future__ import annotations

import os
from pathlib import Path
from unittest.mock import MagicMock

import pytest
from aiohttp.test_utils import TestClient, TestServer
from skill_browser_helpers import _make_app, _write_skill

from kiro_crew.dashboard.handlers.steering import _display_path
from kiro_crew.testing.links import make_dir_link


def _linked_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[Path, Path]:
    """``(link, resolved)``: ``Path.home()`` is a link whose resolved spelling extends its own."""
    target = tmp_path / "home-real"
    target.mkdir()
    link = tmp_path / "home"
    make_dir_link(link, target)
    monkeypatch.setenv("HOME", str(link))
    monkeypatch.setattr(Path, "home", lambda: link)
    return link, link.resolve()


def _plain_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setattr(Path, "home", lambda: home)
    return home


def test_a_path_under_a_linked_home_collapses_once_at_its_front(tmp_path, monkeypatch):
    link, resolved = _linked_home(tmp_path, monkeypatch)
    link_rel = link.relative_to(link.anchor)
    copied = resolved / "backup" / link_rel / "x.md"
    assert _display_path(copied) == os.path.join("~", "backup", str(link_rel), "x.md")
    assert _display_path(resolved / ".kiro" / "steering" / "team.md") == os.path.join(
        "~", ".kiro", "steering", "team.md"
    )
    assert _display_path(link / ".kiro") == os.path.join("~", ".kiro")


def test_a_plain_home_collapses_as_before(tmp_path, monkeypatch):
    home = _plain_home(tmp_path, monkeypatch)
    assert _display_path(home / ".kiro" / "steering" / "x.md") == os.path.join(
        "~", ".kiro", "steering", "x.md"
    )
    assert _display_path(str(home)) == "~"
    outside = tmp_path / "elsewhere" / "x.md"
    assert _display_path(outside) == str(outside)


def test_the_home_spelled_anywhere_but_the_front_or_in_another_case_is_left_alone(
    tmp_path, monkeypatch
):
    home = _plain_home(tmp_path, monkeypatch)
    sibling = str(home) + "-old" + os.sep + "x.md"
    inside_another = str(tmp_path / "backup") + str(home) + os.sep + "x.md"
    other_case = str(tmp_path / "HOME" / "x.md")
    assert _display_path(sibling) == sibling
    assert _display_path(inside_another) == inside_another
    assert _display_path(other_case) == other_case


def test_an_extended_length_spelling_of_the_path_or_the_home_collapses(tmp_path, monkeypatch):
    home = _plain_home(tmp_path, monkeypatch)
    extended = "\\\\?\\" + str(home / ".kiro" / "steering" / "x.md")
    assert _display_path(extended) == os.path.join("~", ".kiro", "steering", "x.md")
    monkeypatch.setattr(Path, "home", lambda: Path("\\\\?\\" + str(home)))
    assert _display_path(home / ".kiro") == os.path.join("~", ".kiro")


def test_a_home_at_the_file_system_root_holds_every_absolute_path(monkeypatch):
    root = Path(os.path.abspath(os.sep))
    monkeypatch.setattr(Path, "home", lambda: root)
    assert _display_path(root / ".kiro" / "steering") == os.path.join("~", ".kiro", "steering")


@pytest.mark.asyncio
async def test_the_skill_tree_root_under_a_linked_home_collapses(tmp_path, monkeypatch):
    _, resolved = _linked_home(tmp_path, monkeypatch)
    monkeypatch.delenv("KIROCREW_HOME", raising=False)
    _write_skill(resolved / ".kiro" / "skills", "demo")
    state = MagicMock(_slots={}, context_builder=None)
    async with TestClient(TestServer(_make_app(state))) as client:
        resp = await client.get("/api/skills/kiro-user/demo/-/tree")
        assert resp.status == 200
        data = await resp.json()
    assert data["root"] == os.path.join("~", ".kiro", "skills", "demo")
