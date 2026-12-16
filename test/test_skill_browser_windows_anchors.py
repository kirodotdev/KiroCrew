"""On Windows the skill browser refuses a value that may reach another share before any stat.

Joined onto a skill root, a share value (``\\\\server\\share\\x``) replaces that root, so a
stat of the join reaches the share's host before the containment check refuses the path.
``_resolve_skill_root`` and ``read_skill_file`` refuse such a value first, with the answer
that check gave. Device paths are judged fail-closed: only a local drive's (``\\\\?\\C:``,
``\\\\.\\C:``) is local, since the other device spellings include aliases of a share. A
drive value, and a value on the root's own share, keep today's checks; off Windows a
backslash is part of a name.
"""

from __future__ import annotations

import errno
import os
from pathlib import Path, WindowsPath
from types import SimpleNamespace
from unittest.mock import MagicMock
from urllib.parse import quote

import pytest
from aiohttp.test_utils import TestClient, TestServer
from skill_browser_helpers import (  # noqa: F401 -- the fixture is requested by name
    _make_app,
    _write_skill,
    fake_home_fixture,
)

import kiro_crew.dashboard.handlers.prompts as prompts
from kiro_crew import kiro_cloud_skills
from kiro_crew.dashboard.handlers import _shared
from kiro_crew.dashboard.handlers._shared import _resolve_skill_root, read_skill_file
from kiro_crew.skills import SkillsLoader

on_windows = pytest.mark.skipif(os.name != "nt", reason="Windows share paths")
off_windows = pytest.mark.skipif(os.name == "nt", reason="POSIX name characters")

#: The host every share value names, so a call on it is told apart from the calls the
#: sensitive-path screens make for any name.
HOST = "host.example"
#: A share in both separator styles, in the device spellings naming one, and through the
#: device namespace's aliases of one.
SHARES = [
    f"\\\\{HOST}@SSL\\s\\x",
    f"//{HOST}/s/x",
    f"\\\\?\\UNC\\{HOST}\\s\\x",
    f"\\\\.\\UNC\\{HOST}\\s\\x",
    f"\\\\?\\GLOBALROOT\\Device\\Mup\\{HOST}\\s\\x",
    f"\\\\.\\GLOBALROOT\\Device\\Mup\\{HOST}\\s\\x",
    f"\\\\?\\GLOBALROOT\\GLOBAL??\\UNC\\{HOST}\\s\\x",
    f"\\\\?\\Global\\UNC\\{HOST}\\s\\x",
    f"\\\\.\\Global\\UNC\\{HOST}\\s\\x",
    f"\\\\.\\C:\\..\\GLOBALROOT\\Device\\Mup\\{HOST}\\s\\x",
]
PREFIXES = ["", "kiro-user/", "kiro-workspace/", "kiro-org/", "kiro-cloud/"]


def _state() -> MagicMock:
    return MagicMock(_slots={}, context_builder=None)


@pytest.fixture
def skills(fake_home, monkeypatch):
    """Every root the resolver searches sits in the test folder; returns the core root."""
    root = fake_home / "skills"
    _write_skill(root, "inside")
    no_extra = SimpleNamespace(skills=SimpleNamespace(extra_paths=[]))
    monkeypatch.setattr(_shared, "skills_dir", lambda: root)
    monkeypatch.setattr(_shared, "_edition_skill_roots", lambda: [])
    monkeypatch.setattr(_shared.KiroCrewConfig, "load", staticmethod(lambda: no_extra))
    monkeypatch.setattr(_shared, "active_project_dir", lambda *_a: fake_home / "project")
    replicas = [("kiro-org", fake_home / "org"), ("kiro-cloud", fake_home / "cloud")]
    monkeypatch.setattr(kiro_cloud_skills, "replica_skill_roots", lambda: replicas)
    monkeypatch.setattr(prompts, "_sel", MagicMock)
    return root


@pytest.fixture
def host_calls(skills, monkeypatch):
    """Paths naming HOST that a stat or resolve was asked for, each answered absent."""
    calls: list[str] = []

    def guarded(real):
        def call(path, *args, **kwargs):
            if isinstance(path, (str, os.PathLike)):
                text = os.fspath(path)
                if isinstance(text, str) and HOST in text.lower():
                    calls.append(text)
                    raise FileNotFoundError(errno.ENOENT, "a share that does not answer", text)
            return real(path, *args, **kwargs)

        return call

    for module, name in ((os, "stat"), (os, "lstat"), (os.path, "isdir"), (os.path, "realpath")):
        monkeypatch.setattr(module, name, guarded(getattr(module, name)))
    return calls


@pytest.mark.parametrize(
    ("path", "share"),
    [
        (r"\\h\s\x", r"\\h\s"),
        ("//H/S/x", r"\\h\s"),
        (r"\\?\UNC\h\s\x", r"\\h\s"),
        (r"\\.\UNC\h\s\x\..\y", r"\\h\s"),
        (r"\\.\UNC\h\s\..\..\o\t\x", ""),
        (r"\\?\GLOBALROOT\Device\Mup\h\s\x", ""),
        (r"\\.\Global\UNC\h\s\x", ""),
        (r"\\?\C:\x", None),
        (r"\\.\C:\a\x\..\y", None),
        (r"\\.\C:\..\GLOBALROOT\x", ""),
        (r"\??\UNC\h\s\x", None),
        (r"C:\x", None),
        ("C:x", None),
        (r"\x", None),
        (r"x\y", None),
    ],
)
def test_the_share_a_value_may_reach_is_read_from_its_spelling_alone(path, share):
    # A ``..`` that stays on its drive or share keeps it; one that climbs past it is an alias.
    assert _shared._unc_share(path) == share


@on_windows
@pytest.mark.parametrize("prefix", PREFIXES)
@pytest.mark.parametrize("value", SHARES)
def test_a_share_name_resolves_to_nothing_before_any_stat(host_calls, prefix, value):
    assert _resolve_skill_root(prefix + value, _state()) is None
    assert host_calls == []


@on_windows
@pytest.mark.parametrize("value", [v for v in SHARES if not v.startswith("/")])
def test_a_share_file_path_is_not_found_before_any_resolve(skills, host_calls, value):
    assert read_skill_file(skills / "inside", value) == ("", "not found")
    assert host_calls == []


@on_windows
@pytest.mark.parametrize("value", SHARES)
def test_every_share_name_the_loader_refuses_resolves_to_nothing(host_calls, value):
    assert not SkillsLoader._safe_name(value)
    assert _resolve_skill_root(value, _state()) is None
    assert host_calls == []


@on_windows
@pytest.mark.asyncio
async def test_the_browse_routes_answer_a_share_value_with_their_404(host_calls):
    value = SHARES[0]
    name = quote("kiro-user/" + value, safe="/:")
    async with TestClient(TestServer(_make_app(_state()))) as client:
        tree = await client.get(f"/api/skills/{name}/-/tree")
        read = await client.get("/api/skills/inside/-/file", params={"path": value})
        assert (tree.status, (await tree.json())["code"]) == (404, "skill_not_found")
        assert (read.status, (await read.json())["error"]) == (404, "not found")
    assert host_calls == []


@on_windows
def test_a_value_on_the_roots_own_share_keeps_todays_checks(host_calls, monkeypatch):
    root = f"\\\\{HOST}\\s\\skills"
    monkeypatch.setattr(_shared, "skills_dir", lambda: Path(root))

    assert _resolve_skill_root(root + "\\x", _state()) is None
    assert host_calls  # stat'ed as before, and refused by the share not answering


@on_windows
def test_a_mapped_roots_own_share_keeps_todays_checks(host_calls, monkeypatch):
    class MappedRoot(WindowsPath):
        def resolve(self, strict=False):
            return Path(f"\\\\{HOST}\\s\\skills")

    monkeypatch.setattr(_shared, "skills_dir", lambda: MappedRoot("Z:\\skills"))

    assert _resolve_skill_root(f"\\\\{HOST}\\s\\skills\\x", _state()) is None
    assert host_calls  # stat'ed as before, and refused by the share not answering


@on_windows
def test_an_unresolvable_root_refuses_a_share_before_any_stat(host_calls, monkeypatch):
    class UnresolvableRoot(WindowsPath):
        def resolve(self, strict=False):
            raise PermissionError(errno.EACCES, "denied", str(self))

    monkeypatch.setattr(_shared, "skills_dir", lambda: UnresolvableRoot("Z:\\skills"))

    assert _resolve_skill_root(SHARES[0], _state()) is None
    assert host_calls == []


@on_windows
def test_a_dotdot_out_of_the_roots_own_share_is_not_found_before_any_resolve(host_calls):
    root = Path(f"\\\\{HOST}\\s\\skills")
    value = f"\\\\.\\UNC\\{HOST}\\s\\..\\..\\other.{HOST}\\t\\x"

    assert read_skill_file(root, value) == ("", "not found")
    assert host_calls == []


@on_windows
def test_a_drive_spelling_of_a_skill_inside_its_root_is_still_served(skills):
    skill = skills / "inside"
    spellings = (str(skill), str(skill).replace("\\", "/"), f"\\\\?\\{skill}", f"\\\\.\\{skill}")
    for name in spellings:
        assert _resolve_skill_root(name, _state()) is not None
    assert read_skill_file(skill.resolve(), str(skill / "SKILL.md"))[1] is None


@on_windows
def test_a_dotdot_that_stays_on_its_drive_keeps_todays_answer(skills):
    skill = (skills / "inside").resolve()
    # Today's answer: the descriptor read refuses a device-path spelling.
    assert read_skill_file(skill, f"\\\\.\\{skill}\\x\\..\\SKILL.md") == ("", "access denied")


@on_windows
def test_a_device_alias_of_a_skill_inside_its_root_resolves_to_nothing(skills):
    # The aliases cannot be told from those of a share, so they are refused as one is.
    assert _resolve_skill_root(f"\\\\?\\Global\\{skills / 'inside'}", _state()) is None


@off_windows
@pytest.mark.parametrize("name", ["a\\b", "C:x", "\\\\host\\s"])
def test_off_windows_a_backslash_or_drive_letter_stays_part_of_the_name(skills, name):
    skill = _write_skill(skills, name)
    (skill / name).write_text("text", encoding="utf-8")

    assert _resolve_skill_root(name, _state()) == skill.resolve()
    assert read_skill_file(skill.resolve(), name) == ("text", None)
