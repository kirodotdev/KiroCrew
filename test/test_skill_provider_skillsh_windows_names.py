"""On Windows a skills.sh bundle holding a file name Windows cannot hold is refused,
naming the file, before anything is written; control characters are refused too, and
names are compared a little more strictly than Windows does. Every other name, and
every name on any other system, comes back as the provider returns it elsewhere. On any
system an install stops, naming the file, at a name that opens a file it already wrote,
unless a top-level SKILL.md or AGENTS.md lands on an earlier spelling of its own name."""

from __future__ import annotations

import sys
from pathlib import Path, PureWindowsPath
from threading import get_ident
from types import SimpleNamespace

import pytest
from aiohttp.test_utils import TestClient, TestServer
from test_skill_discover import fake_home  # noqa: F401 -- requested by name
from test_skill_discover import _download, _make_app, _skillsh_serving, _state_with_skills_loader

from kiro_crew import platform_compat
from kiro_crew.dashboard.handlers import discover as discover_mod
from kiro_crew.skill_providers import skillsh
from kiro_crew.skill_providers.base import SkillProviderError

_SKILL = ("SKILL.md", "---\nname: demo\ndescription: A demo skill\n---\n# Demo\n")


def _bundle(*paths: str) -> list[tuple[str, str]]:
    return [_SKILL, *((path, f"body of {path}\n") for path in paths)]


async def _fetch(monkeypatch, files: list[tuple[str, str]]) -> list[tuple[str, str]] | None:
    provider, _ = _skillsh_serving(monkeypatch, _download(files))
    return await provider.fetch_skill_bundle("acme/repo/demo")


async def _refusal(monkeypatch, files: list[tuple[str, str]]) -> str:
    with pytest.raises(SkillProviderError) as caught:
        await _fetch(monkeypatch, files)
    assert caught.value.code == "refused"
    return caught.value.message


# The bundle's extra file names, and how the refusal shows the one it names.
_UNHOLDABLE = [
    pytest.param(("Run.py", "run.py"), "'run.py'", id="case-only-pair"),
    pytest.param(("a/SKILL.md", "A/skill.md"), "'A/skill.md'", id="case-only-pair-in-folders"),
    pytest.param(("rules", "Rules/a.md"), "'Rules/a.md'", id="file-and-folder-by-case"),
    pytest.param(("Rules/a.md", "rules"), "'rules'", id="folder-then-file-by-case"),
    pytest.param(("rules", "rules/a.md"), "'rules/a.md'", id="file-and-folder-same-spelling"),
    pytest.param(("rules/a.md", "rules"), "'rules'", id="folder-then-file-same-spelling"),
    # Stricter than Windows: case folding makes these one name, and Windows keeps two.
    pytest.param(("straße.md", "strasse.md"), "'strasse.md'", id="pair-equal-by-case-folding"),
    pytest.param(("fıle.md", "FILE.md"), "'FILE.md'", id="pair-equal-by-upper-case"),
    pytest.param(("trail.", "trail"), "'trail.' has a name ending in a dot", id="trailing-dot"),
    pytest.param(("notes.md ",), "'notes.md ' has a name ending in a space", id="trailing-space"),
    pytest.param(("notes./a.md",), "'notes./a.md'", id="folder-trailing-dot"),
    pytest.param(("notes:v2.md",), "'notes:v2.md'", id="colon"),
    pytest.param(("what?.md",), "'what?.md'", id="question-mark"),
    pytest.param(("a*b.md",), "'a*b.md'", id="asterisk"),
    pytest.param(("a<b>.md",), "'a<b>.md'", id="angle-brackets"),
    pytest.param(('say"hi".md',), "'say\"hi\".md'", id="double-quote"),
    pytest.param(("a|b.md",), "'a|b.md'", id="pipe"),
    pytest.param(
        ("rules\\a.md",),
        "'rules\\a.md' has '\\'",
        id="backslash",
        # With the flag off, a Windows host's PurePath still reads it as rules/a.md.
        marks=pytest.mark.skipif(sys.platform == "win32", reason="a backslash is a separator"),
    ),
    pytest.param(("bell\x07.md",), "'bell\\x07.md'", id="control-character"),
    pytest.param(("del\x7f.md",), "'del\\x7f.md'", id="delete-character"),
    pytest.param(("next\x85line.md",), "'next\\x85line.md'", id="c1-control-character"),
    pytest.param(("aux.md",), "'aux.md' uses 'aux'", id="device-name"),
    pytest.param(("CON",), "'CON' uses 'CON'", id="device-name-bare"),
    pytest.param(("nul/notes.md",), "'nul/notes.md'", id="device-name-folder"),
    pytest.param(("com1 .md",), "'com1 .md' uses 'com1'", id="device-name-and-space"),
    pytest.param(("com¹.md",), "'com¹.md'", id="superscript-port"),
    pytest.param(("CONIN$",), "'CONIN$'", id="console-name"),
    pytest.param(("logs/conout$.txt",), "'logs/conout$.txt'", id="console-name-in-folder"),
    pytest.param(("conın$.md",), "'conın$.md'", id="device-name-by-upper-case"),
]

_LONG = "-".join(["folder"] * 40)

# Refusals naming the longest paths each message can carry, and how each ends.
_LONG_REFUSALS = [
    pytest.param((f"{_LONG}/notes:v2.md",), "in a file name.", id="reserved-character"),
    pytest.param((f"{_LONG}/bell\x07.md",), "'\\x07' in its name.", id="control-character"),
    pytest.param((f"{_LONG}/notes.md ",), "which Windows drops.", id="trailing-space"),
    pytest.param((f"{_LONG}/aux.md",), "for a device.", id="device-name"),
    pytest.param((f"{_LONG}/Run.py", f"{_LONG}/run.py"), "case is ignored.", id="case-pair"),
    pytest.param((f"{_LONG}/{_LONG}.md", _LONG.upper()), "case is ignored.", id="file-and-folder"),
    pytest.param((f"{_LONG}/{_LONG}.md", _LONG), "a folder.", id="file-and-folder-same-spelling"),
]

# Names Windows can hold. GitHub's narrower allowlist refuses several of these.
_HOLDABLE = [
    pytest.param(("my notes.md", " lead.md"), id="spaces"),
    pytest.param(("café.md", "日本語.md"), id="non-ascii"),
    pytest.param(("scripts/__init__.py", ".hidden", "a.b.c"), id="dots-and-underscores"),
    pytest.param(("./AGENTS.md", "rules//a.md"), id="dot-and-empty-segments"),
    pytest.param(("Rules/a.md", "rules/b.md"), id="folders-differing-in-case"),
    pytest.param(("com10.md", "con-notes.md", "auxiliary.md", "nullable"), id="near-devices"),
    pytest.param(("conin.md", "com⁴.md"), id="near-console-and-ports"),
    pytest.param(("a/b/c/d/e/f/g.md",), id="deep"),
    pytest.param(("rules/a.md", "rules/a.md"), id="same-name-twice"),
]


@pytest.fixture
def on_windows(monkeypatch):
    monkeypatch.setattr(platform_compat, "IS_WINDOWS", True)


@pytest.mark.asyncio
@pytest.mark.usefixtures("on_windows")
class TestOnWindows:
    @pytest.mark.parametrize("names,shown", _UNHOLDABLE)
    async def test_an_unholdable_name_refuses_the_bundle(self, monkeypatch, names, shown):
        message = await _refusal(monkeypatch, _bundle(*names))
        assert message.startswith("Can't install this skill on Windows: ") and shown in message
        # Elsewhere the same bundle comes back as sent.
        monkeypatch.setattr(platform_compat, "IS_WINDOWS", False)
        assert await _fetch(monkeypatch, _bundle(*names)) == _bundle(*names)

    @pytest.mark.parametrize("names", _HOLDABLE)
    async def test_a_holdable_name_comes_back_as_it_does_elsewhere(self, monkeypatch, names):
        # Main's provider folds `./a` and `a//b` and keeps one entry per path, on every system.
        on_windows = await _fetch(monkeypatch, _bundle(*names))
        monkeypatch.setattr(platform_compat, "IS_WINDOWS", False)
        assert on_windows == await _fetch(monkeypatch, _bundle(*names))

    async def test_agents_md_comes_back_unless_skill_md_is_a_folder(self, monkeypatch):
        for other in ("rules/a.md", "SKILL.md", "skill.md"):
            files = [("AGENTS.md", "# Agents\n"), (other, "# other\n")]
            assert await _fetch(monkeypatch, files) == files
        # With no SKILL.md, the install writes AGENTS.md's text to SKILL.md, which a folder blocks.
        files = [("AGENTS.md", "# Agents\n"), ("skill.md/a.md", "a\n")]
        assert "'SKILL.md' and 'skill.md/a.md' need" in await _refusal(monkeypatch, files)

    async def test_a_name_the_provider_drops_is_not_judged(self, monkeypatch):
        # skills.sh drops a ".." name before the check, as it does elsewhere.
        assert await _fetch(monkeypatch, _bundle("../x:y.md")) == [_SKILL]

    @pytest.mark.parametrize(
        "names",
        [("rules\\guide.md", "rules/guide.md"), ("\\rules\\guide.md",)],
        ids=["merges-two-entries", "roots-a-path"],
    )
    async def test_a_backslash_is_refused_before_it_reads_as_a_separator(self, monkeypatch, names):
        # A Windows host's PurePath folds the backslash, which drops the pair's second entry
        # or gives a rooted path the writer skips.
        monkeypatch.setattr(skillsh, "PurePath", PureWindowsPath)
        message = await _refusal(monkeypatch, _bundle(*names))
        assert f"'{names[0]}' has '\\'" in message

    @pytest.mark.parametrize("names,end", _LONG_REFUSALS)
    async def test_a_refusal_naming_long_paths_is_shown_whole(self, monkeypatch, names, end):
        message = await _refusal(monkeypatch, _bundle(*names))
        assert message.endswith(end)
        assert discover_mod._safe_reason(message) == message

    async def test_a_refusal_shows_where_two_long_paths_differ(self, monkeypatch):
        folder = "-".join(["folder"] * 25)
        message = await _refusal(monkeypatch, _bundle(f"{folder}/Notes.md", f"{folder}/notes.md"))
        assert "/notes.md' and '" in message
        assert message.endswith("/Notes.md' are one name when case is ignored.")
        # And where they differ in a middle folder.
        names = [f"{'a' * 30}/{case}/{'b' * 30}.md" for case in ("Rules", "rules")]
        message = await _refusal(monkeypatch, _bundle(*names))
        assert "/Rules/" in message and "/rules/" in message

    async def test_a_path_twice_as_deep_costs_about_twice_the_work(self, monkeypatch):
        # Work is the characters folded; a walk that folds every whole prefix
        # does four times the work at twice the depth.
        folded, work, fold = [], [], skillsh._fold
        monkeypatch.setattr(skillsh, "_fold", lambda name: folded.append(len(name)) or fold(name))
        for depth in (2_000, 4_000):
            path = "a/" * (depth - 1) + "b.md"
            assert await _fetch(monkeypatch, _bundle(path)) == _bundle(path)
            work.append(sum(folded))
        assert work[1] - work[0] < 2.2 * work[0]

    async def test_the_check_runs_off_the_event_loop(self, monkeypatch):
        # Millions of folder levels would hold the loop for seconds, near its stall watchdog.
        threads, fold = [], skillsh._fold
        monkeypatch.setattr(skillsh, "_fold", lambda n: threads.append(get_ident()) or fold(n))
        assert await _fetch(monkeypatch, _bundle("a.md")) and threads and get_ident() not in threads


@pytest.mark.parametrize(
    "name",
    ["a" * lead + "\x07" + "b" * 40 for lead in range(24, 29)]
    + ["a" * 40 + "\x07" + "b" * trail for trail in range(25, 30)],
)
def test_a_long_name_is_cut_between_characters_never_inside_an_escape(name):
    shown = skillsh._shown(name)
    assert len(shown) <= 62
    assert shown.count("\\") == shown.count("\\x07") == shown.count("x07")


async def _install(home: Path, monkeypatch, files: list[tuple[str, str]]):
    monkeypatch.setattr(discover_mod, "_registry", discover_mod._registry)
    state, skills_dir = _state_with_skills_loader(home)
    provider, _ = _skillsh_serving(monkeypatch, _download(files))
    async with TestClient(TestServer(_make_app(state, provider))) as client:
        body = {"provider": "skillsh", "skill_id": "acme/repo/demo"}
        resp = await client.post("/api/skills/-/discover/install", json=body)
        return resp.status, await resp.json(), skills_dir


def _disk_opens(monkeypatch, name: str, *aliases: str, windows: bool = False) -> None:
    # Each alias opens the file it stands for; only the provider's Windows check sees the flag.
    monkeypatch.setattr(skillsh, "platform_compat", SimpleNamespace(IS_WINDOWS=windows))

    def alias_open(path, *args, _open=Path.open, **kwargs):
        return _open(path.with_name(name) if path.name in aliases else path, *args, **kwargs)

    monkeypatch.setattr(Path, "open", alias_open)


@pytest.mark.asyncio
@pytest.mark.usefixtures("fake_home")
class TestInstall:
    @pytest.mark.usefixtures("on_windows")
    async def test_on_windows_it_refuses_before_writing(self, tmp_path, monkeypatch):
        files = _bundle("rules/a.md", "notes:v2.md")
        status, body, skills_dir = await _install(tmp_path, monkeypatch, files)
        assert (status, body["code"]) == (502, "refused")
        assert "'notes:v2.md'" in body["error"]
        assert not (skills_dir / "skillsh").exists()

    @pytest.mark.parametrize(
        "name, alias", [("LongFileName.md", "LONGFI~1.MD"), ("Notes.md", "notes.md")]
    )
    async def test_it_stops_at_a_name_for_a_written_file(self, tmp_path, monkeypatch, name, alias):
        # An NTFS short name, which no name check predicts, or a case the disk ignores, which
        # the Windows check refuses first. Written over, that file's text is kept nowhere else.
        _disk_opens(monkeypatch, name, alias)
        status, body, skills_dir = await _install(tmp_path, monkeypatch, _bundle(name, alias))
        assert (status, body.get("code")) == (500, "bundle_write_failed"), body
        assert f"({alias}): an earlier entry of the bundle is at this path" in body["error"]
        assert not [path for path in skills_dir.rglob("*") if path.is_file()]

    @pytest.mark.parametrize("windows", [False, True])
    @pytest.mark.parametrize(
        "lead, one, two",
        [
            ([], "skill.md", "SKILL.md"),
            ([], "agents.md", "AGENTS.md"),
            ([], "Skill.md", "ſkill.md"),
            ([_SKILL], "AGENTS.md", "agents.md"),
        ],
    )
    async def test_a_later_spelling_lands(self, tmp_path, monkeypatch, lead, one, two, windows):
        # On a disk that ignores case, both spellings open the one instruction file.
        _disk_opens(monkeypatch, two.upper().replace(".MD", ".md"), one, two, windows=windows)
        files = [*lead, (one, "# other\n"), (two, _SKILL[1])]
        status, body, skills_dir = await _install(tmp_path, monkeypatch, files)
        assert (status, body.get("file_count")) == (200, len(files)), body
        assert [p.read_text(encoding="utf-8") for p in skills_dir.rglob("SKILL.md")] == [_SKILL[1]]
