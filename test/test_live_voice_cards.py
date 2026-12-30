"""Which card a spoken yes may answer, the sentence that reads it out, and what a clear yes is."""

from __future__ import annotations

import asyncio
import json
import os
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from kiro_crew import person_ask
from kiro_crew.agent_sdk.project_config_gate import _INSTRUCTION_FILES
from kiro_crew.dashboard import crew_api_approvals
from kiro_crew.dashboard import live_voice_cards as mod
from kiro_crew.dashboard.chat_turn.override_card import _flagged_card_meta
from kiro_crew.heartbeat import HEARTBEAT_FILE
from kiro_crew.memory import MEMORY_DIR_NAME, PREFERENCES_FILE, PROJECTS_FILE
from kiro_crew.project_scan import MANIFESTS
from kiro_crew.trust_patterns import path_trust_key


def _shell(command: str, **more: str) -> dict[str, str]:
    return {
        "is_shell": "1",
        "full_command": command,
        "trust_command_grantable": "1",
        "own_call": "1",
        **more,
    }


def _edit(path: str, tool: str = "fs_write") -> dict[str, str]:
    return {
        "tool_name": tool,
        "tool_input": f"--- {path}\n+++ {path}\n@@ -1 +1 @@\n-Hello\n+Hello.",
        "own_text": "1",
        "trust_command_key": path_trust_key(tool, path),
        "trust_command_grantable": "1",
        "own_call": "1",
    }


@pytest.mark.parametrize(
    ("command", "says"),
    [
        ("pytest -q test/test_a.py", "run the tests with pytest on test/test_a.py"),
        ("cd web && npm test", "run the tests with npm in web"),
        ("npm run format:check", "run the script format:check with npm"),
        ("pnpm run typecheck", "run the script typecheck with pnpm"),
        ("go test ./...", "run the tests with go in this folder and all folders below it"),
        ("pytest .", "run the tests with pytest in this folder"),
        ("pytest", "run the tests with pytest"),
        ("cd web/electron && npm test", "run the tests with npm in the folder electron of web"),
        ("cd web_electron && npm test", "run the tests with npm in web_electron"),
        ("cargo build", "build the project with cargo"),
        ("python -m pytest test/", "run the tests with pytest on test/"),
        ("cd web && npm run build", "run the script build with npm in web"),
    ],
)
def test_an_ordinary_command_is_said_in_one_sentence(command: str, says: str) -> None:
    asked = mod._asks(_shell(command), "")
    assert asked is not None and asked[0] == says
    card = mod.Card("s", "r", "m", *asked)
    assert card.text("task 2", False) == f"Task 2 wants to {says}. Say go ahead to allow it."
    assert card.text("task 2", True).startswith("任务2想") and card.text("task 2", True).endswith(
        "说同意就做。"
    )


@pytest.mark.parametrize(
    "command",
    [
        "rm -rf build",
        "git push",
        "git push --force origin main",
        "git reset --hard",
        "git -c core.sshCommand=x fetch",
        "npm publish",
        "npm run deploy",
        "npm run release:prod",
        "make clean",
        "make test clean",
        "make test",
        "make build",
        "npm install",
        "npm ci",
        "uv sync",
        # An install runs the package's code, and one letter off can not be heard.
        "npm install lodash",
        "npm i lodash",
        "pnpm add lodash",
        "yarn add lodash",
        "pip install requests",
        "uv add requests",
        "uv pip install requests",
        "poetry add requests",
        "cargo add serde",
        # A setting of theirs can add what the sentence would leave out.
        "git fetch",
        "git fetch origin",
        "git commit -m x",
        "ruff check",
        "ruff check src",
        "flake8",
        "mypy src",
        "eslint src",
        "cargo clippy",
        "go vet ./...",
        # Only a whole name that everybody uses for the same thing says what a script does.
        "npm run build-pushImage",
        "npm run test-deleteUsers",
        "npm run build.publishAll",
        "npm run test-email",
        "npm run build_docs",
        "npm run test:e2e",
        "npm run Build",
        "git add -A",
        "git add docs",
        "git add App.xcodeproj",
        "pytest unit docs",
        "npm install a b",
        "uv add --dev ruff",
        "npm install -D lodash",
        "pytest . tests/unit",
        "go test ./cmd ./...",
        "go test ./cmd/...",
        "go test ...",
        "pytest ./...",
        "npm run build__spec",
        "npm run _test_",
        "npm run build-_docs_-local",
        "pytest a/b/c/d/e",
        "cd web && git add .",
        "git commit -am 'all'",
        "make distclean",
        "make docs",
        "npm run test:publish",
        "pytest @options",
        "git add docs/README.md",
        "cd /somewhere/else && npm test",
        "cd ../other && npm test",
        "cd a/b/c && npm test",
        "tsc --build --clean",
        "npm test -- --updateSnapshot",
        "pytest -p plugin",
        "pytest --basetemp=/",
        "pytest /etc",
        "ruff clean",
        "ruff check --fix",
        "eslint --fix .",
        "go build -o /usr/local/bin/x",
        "git commit --amend",
        "git commit -m x --no-verify",
        "git fetch https://example.com/x",
        "git add ../other/x",
        "npm run build -- --prod",
        "npm install --registry x lodash",
        "cargo test --manifest-path x",
        "cargo build --release",
        "pytest report_in_docs",
        "cd this_folder && pytest",
        "gh pr merge 12",
        "curl -X POST https://example.com -d @file",
        "npm test && git push",
        "npm test; rm -rf ~",
        "npm test > ~/.zshrc",
        "npm test $(rm -rf x)",
        "npm test\nrm x",
        "npm test\n",
        "npm\ttest",
        "npm test \x1b[2K",
        "npm test\r",
        "npm\u200b test",
        "cd web && npm test && git push",
        "cd $(rm x) && npm test",
        "LD_PRELOAD=x npm test",
        "npm install https://example.com/x.tgz",
        "pip install --index-url https://example.com x",
        "npm install a b c d",
        "python setup.py",
        "bash run.sh",
        "sudo npm test",
        "echo 'unclosed",
        "",
    ],
)
def test_every_other_command_needs_a_click(command: str) -> None:
    assert mod._asks(_shell(command), "") is None


@pytest.mark.parametrize(
    "rule",
    [
        "deny_override_rule",
        "soft_confirm",
        "soft_confirm_why",
        "deny_override_irreversible",
        "aws_first_use",
        "mode_set_aside",
        "session_allow",
        "web_ask_rule",
        "safety_flagged",
        "a_mark_of_tomorrow",
    ],
)
def test_a_card_with_a_rule_of_its_own_needs_a_click(rule: str) -> None:
    assert mod._asks(_shell("npm test", **{rule: "1"}), "") is None


@pytest.mark.parametrize(
    "warns",
    ["safety_flagged", "aws_first_use", "soft_confirm_why", "deny_override_irreversible"],
)
def test_a_card_that_warns_a_client_is_never_an_ordinary_one(warns: str) -> None:
    card = _shell("npm test")
    assert crew_api_approvals._marks(card) is None and mod._asks(card, "") is not None
    card[warns] = "1"
    assert crew_api_approvals._marks(card) and mod._asks(card, "") is None


def test_a_call_the_safety_check_flagged_needs_a_click() -> None:
    """Its yes counts only from a card that said so, and the spoken question does not."""
    card = _shell("npm test")
    assert mod._asks(card, "") is not None
    marks = person_ask.flag_card_mark(SimpleNamespace(kas_flagged="It sends data away."))
    assert marks and mod._asks({**card, **marks}, "") is None
    _flagged_card_meta(card)
    assert mod._asks({**card, **marks}, "") is None


def test_a_command_that_runs_somewhere_else_needs_a_click() -> None:
    here = json.dumps({"command": "npm test", "description": "Run the tests"})
    there = json.dumps({"command": "npm test", "cwd": "/work/other"})
    assert mod._asks(_shell("npm test", tool_input=here), "") is not None
    assert mod._asks(_shell("npm test", tool_input="npm test"), "") is not None
    assert mod._asks(_shell("npm test", tool_input=there), "") is None
    assert mod._asks(_shell("npm test", tool_input=there), "/work/app") is None
    assert mod._asks(_shell("npm test", tool_input=there), "/work/other") is not None
    for folder, ordinary in ((".", True), ("/work/other/", True), ("..", False), ("web", False)):
        given = json.dumps({"command": "npm test", "cwd": folder})
        asked = mod._asks(_shell("npm test", tool_input=given), "/work/other")
        assert (asked is not None) is ordinary, folder


def test_a_command_the_card_does_not_show_whole_needs_a_click() -> None:
    assert mod._asks({**_shell("npm test"), "trust_command_grantable": ""}, "") is None


@pytest.mark.parametrize(
    ("path", "ordinary"),
    [
        ("/work/app/README.md", True),
        ("/work/app/.git/hooks/pre-commit", False),
        ("/etc/hosts", False),
        ("/work/application/x.py", False),
        ("/work/app/docs/README.md", True),
        ("/work/app/a/b/c/README.md", False),
        ("/work/app", False),
        ("/work/app/a name with\nlines", False),
        ("/work/app/report_in_docs.md", False),  # read aloud, that is "report" in "docs"
        ("/work/app/test_login.py", True),
        ("/work/app/web/app.tsx", True),
        ("/work/app/.env", False),
        ("/work/app/server.pem", False),
        ("/work/app/id_rsa", False),
        ("/work/app/.github/workflows/ci.yml", False),
        ("/work/app/Dockerfile", False),
        ("/work/app/Makefile", False),
        ("/work/app/buildspec.yml", False),
        ("/work/app/package.json", False),
        ("/work/app/deploy.sh", False),
        ("/work/app/api_keys.py", False),
        ("/work/app/credentials.md", False),
        ("/work/app/secrets/notes.md", False),
        # Other programs obey these, whatever their ending is.
        ("/work/app/web/vite.config.ts", False),
        ("/work/app/karma.conf.js", False),
        ("/work/app/setup.py", False),
        ("/work/app/Package.swift", False),
        ("/work/app/packages/web/app.ts", True),
        ("/work/app/test/conftest.py", False),
        ("/work/app/gulpfile.js", False),
        ("/work/app/build.rs", False),
        ("/work/app/app/settings.py", False),
        ("/work/app/config/routes.rb", False),
        ("/work/app/requirements.txt", False),
        ("/work/app/CMakeLists.txt", False),
        ("/work/app/src/accessToken.ts", False),
        ("/work/app/AGENTS.md", False),
        ("/work/app/CLAUDE.md", False),
        ("/work/app/skills/SKILL.md", False),
        ("/work/app/SOUL.md", False),
        ("/work/app/vitest.workspace.ts", False),
        ("/work/app/Project.swift", False),
        ("/work/app/sitecustomize.py", False),
        ("/work/app/usercustomize.py", False),
        ("/work/app/workspace/project/customize.ts", True),
    ],
)
def test_only_a_plain_file_of_the_project_is_ordinary(path: str, ordinary: bool) -> None:
    assert (mod._asks(_edit(path), "/work/app") is not None) is ordinary
    assert mod._asks(_edit(path), "") is None, "no project, no way to tell"
    assert mod._asks(_edit(path, "delete_file"), "/work/app") is None
    linked = {
        **_edit(path),
        "trust_command_grantable": "",
    }  # what the card's maker did not vouch for
    assert mod._asks(linked, "/work/app") is None


@pytest.mark.parametrize("name", MANIFESTS)
def test_a_package_manifest_needs_a_click(name: str) -> None:
    """The repository's own list of them, so a new one there is judged here too."""
    assert mod._asks(_edit(f"/work/app/{name}"), "/work/app") is None


@pytest.mark.parametrize("tool", ["fs_write", "fs_append", "str_replace"])
def test_a_write_that_brings_no_text_needs_a_click(tool: str) -> None:
    """It empties the file or takes something out, and "change the file" says neither."""
    assert mod._asks(_edit("/work/app/a.md", tool), "/work/app") is not None
    assert mod._asks({**_edit("/work/app/a.md", tool), "own_text": ""}, "/work/app") is None


@pytest.mark.parametrize("name", ["text", "content", "file_text", "newStr", "new_str"])
def test_the_new_text_is_read_from_the_call_itself(name: str) -> None:
    assert mod.brings_text({"path": "/p/a.md", "oldStr": "a", name: "b"})
    for given in ({"oldStr": "a", name: ""}, {name: " \n"}, {name: None}, {}, None):
        assert not mod.brings_text(given)


@pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="needs a pipe with a name")
def test_what_is_no_plain_file_is_told_from_one(tmp_path: Path) -> None:
    home = Path(os.path.realpath(tmp_path))
    file, new, pipe = home / "a.md", home / "new" / "b.md", home / "c.md"
    file.write_text("one")
    os.mkfifo(pipe)
    assert mod.is_plain_file(str(file)) and mod.is_plain_file(str(new))
    assert not mod.is_plain_file(str(pipe)) and not mod.is_plain_file(str(home))
    assert not mod.is_plain_file(str(home / "a\0.md"))


def _agent_loads(agent_home: Path, *resources: str, **more: Any) -> None:
    """The definition that the program of the chat's agent starts with."""
    spec = {"name": "kirocrew", "resources": list(resources), **more}
    (agent_home / "agents").mkdir(parents=True, exist_ok=True)
    (agent_home / "agents" / "kirocrew.json").write_text(json.dumps(spec))


def _may_be_answered(path: Path, project: Path) -> bool:
    """Whether a spoken yes can answer the card that asks to change *path*."""
    if mod._asks(_edit(str(path)), str(project)) is None:
        return False
    return mod.is_as_read(mod.Card("s", "r", "m", "", "", path=str(path), project=str(project)))


@pytest.fixture
def homes(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> dict[str, Path]:
    """Kiro Crew's own folder, the agent program's, and a repository of the person's."""
    home = Path(os.path.realpath(tmp_path))
    monkeypatch.setenv("KIROCREW_HOME", str(home / "crew"))
    monkeypatch.setenv("KIRO_HOME", str(home / "agent"))
    _agent_loads(home / "agent", "file://.kiro/steering/**/*.md", "file://AGENTS.md")
    return {"crew": home / "crew", "agent": home / "agent", "repo": home / "repo"}


@pytest.mark.parametrize(
    ("where", "project", "file"),
    [
        # By its name, in any project: the names are the ones that the code opens.
        *[("repo", "", name) for name in (HEARTBEAT_FILE, "KIRO.md", *_INSTRUCTION_FILES)],
        *[("repo", "", f"{MEMORY_DIR_NAME}/{name}") for name in (PREFERENCES_FILE, PROJECTS_FILE)],
        ("repo", MEMORY_DIR_NAME, PREFERENCES_FILE),
        ("repo", f"{MEMORY_DIR_NAME}/history", "today.md"),
        ("repo", "", "steering/style.md"),
        # By its place, in the folders of Kiro Crew and of the agent's program.
        ("crew", "", "crons/nightly.py"),
        ("crew", "", "skills/auto/run.py"),
        ("crew", "", "apps/todo/server.py"),
        ("crew", "", "workflows/ship.js"),
        ("crew", "", "prompts/review.md"),
        ("crew", "", "members/briefing.md"),
        ("crew", "", "themes/persona.md"),
        ("crew", "themes", "persona.md"),
        ("crew", "", "notes.md"),
        ("crew", "", "workspace.md"),
        ("crew", "workspace", HEARTBEAT_FILE),
        ("crew", f"workspace/{MEMORY_DIR_NAME}", PREFERENCES_FILE),
        ("crew", f"workspace/{MEMORY_DIR_NAME}/history", "today.md"),
        ("crew", "workspace/.kiro", "prompts/review.md"),
        ("agent", "", "steering/style.md"),
        ("agent", "", "prompts/review.md"),
        ("agent", "", "hooks/after.py"),
        ("agent", "", "agents/helper.md"),
        # A project that is such a folder itself.
        ("repo", ".kiro", "prompts/review.md"),
        ("repo", ".kiro/hooks", "after.py"),
        ("repo", ".claude", "commands/ship.md"),
        ("repo", ".claude", "rules/style.md"),
        ("repo", ".claude", "rules/worktrees/style.md"),
        ("repo", "worktrees/fix/.claude", "rules/style.md"),
    ],
)
def test_a_file_that_kiro_crew_loads_itself_needs_a_click(
    homes: dict[str, Path], where: str, project: str, file: str
) -> None:
    folder = homes[where] / project
    assert not _may_be_answered(folder / file, folder)
    assert not _may_be_answered(folder / file.upper().replace(".MD", ".md"), folder)


@pytest.mark.parametrize(
    ("where", "project", "file"),
    [
        ("crew", "workspace", "report.md"),
        ("crew", "workspace-ada", "src/app.py"),
        ("crew", "workspace/worktrees/ada/app", "src/app.py"),
        ("repo", "", "docs/memories.md"),
        ("repo", "", "src/heartbeat.py"),
        ("repo", "", "src/hooks/usePlan.ts"),
        ("repo", "", "prompts/review.md"),
        ("repo", ".claude/worktrees/fix", "src/app.py"),
        ("repo", ".worktrees/fix", "src/app.py"),
    ],
)
def test_the_work_of_a_chat_is_still_answered_by_voice(
    homes: dict[str, Path], where: str, project: str, file: str
) -> None:
    folder = homes[where] / project
    assert _may_be_answered(folder / file, folder)


def test_an_ordinary_document_is_still_answered_by_voice(homes: dict[str, Path]) -> None:
    """An existing one and a new one, in a repository and in a chat's workspace."""
    for folder in (homes["repo"], homes["crew"] / "workspace"):
        folder.mkdir(parents=True)
        (folder / "README.md").write_text("one")
        assert _may_be_answered(folder / "README.md", folder)
        assert _may_be_answered(folder / "report.md", folder)


@pytest.mark.parametrize("exists", [True, False])
@pytest.mark.parametrize(
    ("resource", "click", "voice"),
    [
        ("notes/*.md", "notes/team.md", "report.md"),
        ("notes/**/*.md", "notes/api/team.md", "notes/app.py"),
        ("notes/team.md", "notes/team.md", "notes/report.md"),
        ("notes/*", "notes/app.py", "src/app.py"),
        ("**/*.md", "report.md", "src/app.py"),
    ],
)
def test_what_the_definition_of_the_agent_loads_needs_a_click(
    homes: dict[str, Path], resource: str, click: str, voice: str, exists: bool
) -> None:
    """Also a file that is not there yet and that the next session would load."""
    repo = homes["repo"]
    _agent_loads(homes["agent"], f"file://{resource}")
    for name in (click, voice) if exists else ():
        (repo / name).parent.mkdir(parents=True, exist_ok=True)
        (repo / name).write_text("one")
    assert not _may_be_answered(repo / click, repo)
    assert _may_be_answered(repo / voice, repo)


def test_the_prompt_of_the_agent_and_what_claude_md_brings_in_need_a_click(
    homes: dict[str, Path],
) -> None:
    repo = homes["repo"]
    (repo / "docs").mkdir(parents=True)
    _agent_loads(homes["agent"], prompt=(repo / "docs" / "persona.md").as_uri())
    (repo / "docs" / "rules.md").write_text("one")
    (repo / "CLAUDE.md").write_text("Follow @docs/rules.md")
    assert not _may_be_answered(repo / "docs" / "persona.md", repo)
    assert not _may_be_answered(repo / "docs" / "rules.md", repo)
    assert _may_be_answered(repo / "docs" / "report.md", repo)


def test_what_a_harness_profile_s_claude_md_brings_in_needs_a_click(
    homes: dict[str, Path],
) -> None:
    """A profile chat reads its own directory's CLAUDE.md, whichever chat asks."""
    from kiro_crew.agent_sdk import harness_profiles as hp

    repo, profile_dir = homes["repo"], homes["crew"].parent / "claude-work"
    (repo / "docs").mkdir(parents=True)
    profile_dir.mkdir()
    (repo / "docs" / "rules.md").write_text("one")
    (profile_dir / "CLAUDE.md").write_text("Follow @../repo/docs/rules.md and @../repo/docs/new.md")
    assert _may_be_answered(repo / "docs" / "rules.md", repo)
    table = {"claude-work": {"base": "claude", "env": {"CLAUDE_CONFIG_DIR": str(profile_dir)}}}
    hp.install(hp.parse_harness_profiles(table))
    try:
        assert not _may_be_answered(repo / "docs" / "rules.md", repo)
        assert not _may_be_answered(repo / "docs" / "new.md", repo)
        assert _may_be_answered(repo / "docs" / "report.md", repo)
    finally:
        hp.install({})


def test_what_claude_md_names_before_it_is_there_needs_a_click(homes: dict[str, Path]) -> None:
    """The import works from the moment the file is there. A folder that is named is no import."""
    repo = homes["repo"]
    (repo / "notes").mkdir(parents=True)
    (repo / "CLAUDE.md").write_text("Follow @notes/team.md and what is in @notes/ too")
    (repo / "CLAUDE.local.md").symlink_to(repo / "notes" / "mine.md")
    assert not _may_be_answered(repo / "notes" / "team.md", repo)
    assert not _may_be_answered(repo / "notes" / "mine.md", repo)
    assert _may_be_answered(repo / "notes" / "report.md", repo)


@pytest.mark.parametrize("exists", [True, False])
def test_the_name_of_the_project_folder_is_no_pattern(homes: dict[str, Path], exists: bool) -> None:
    """The loader looks for the entry's pattern below the folder, whatever that is called."""
    project = homes["repo"] / "client[1]"
    (project / "notes" / "api").mkdir(parents=True)
    _agent_loads(homes["agent"], "file://notes/*.md", "file://notes/api/one.md")
    names = ("notes/team.md", "notes/api/one.md", "notes/api/app.py", "report.md")
    for name in names if exists else ():
        (project / name).write_text("one")
    assert [_may_be_answered(project / name, project) for name in names] == [
        False,
        False,
        True,
        True,
    ]


@pytest.mark.parametrize("exists", [True, False])
@pytest.mark.parametrize(
    ("link", "to"),
    [
        (".kiro/steering/style.md", "notes/team.md"),  # one of the entries that no spec names
        ("AGENTS.md", "notes/team.md"),
        ("rules/team.md", "notes/team.md"),
        ("rules/shared", "notes"),
    ],
)
def test_what_a_link_of_the_loader_leads_to_needs_a_click(
    homes: dict[str, Path], link: str, to: str, exists: bool
) -> None:
    repo = homes["repo"]
    (repo / "notes").mkdir(parents=True)
    (repo / link).parent.mkdir(parents=True, exist_ok=True)
    (repo / link).symlink_to(repo / to)
    _agent_loads(homes["agent"], "file://rules/*.md", "file://rules/*/*.md")
    for name in ("team.md", "app.py") if exists else ():
        (repo / "notes" / name).write_text("one")
    assert not _may_be_answered(repo / "notes" / "team.md", repo)
    assert _may_be_answered(repo / "notes" / "app.py", repo)


def test_a_definition_that_can_not_be_told_leaves_the_card_for_a_click(
    homes: dict[str, Path],
) -> None:
    repo = homes["repo"]
    assert _may_be_answered(repo / "report.md", repo)
    own = repo / ".kiro" / "agents" / "kirocrew.json"  # the program reads this one first
    own.parent.mkdir(parents=True)
    own.write_text("{}")
    assert not _may_be_answered(repo / "report.md", repo)
    own.unlink()
    (homes["agent"] / "agents" / "kirocrew.json").write_text("not a definition")
    assert not _may_be_answered(repo / "report.md", repo)


def test_the_folder_of_the_agents_program_counts_also_in_a_workspace(
    homes: dict[str, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    folder = homes["crew"] / "workspace" / "agent"
    monkeypatch.setenv("KIRO_HOME", str(folder))
    _agent_loads(folder)
    assert not _may_be_answered(folder / "prompts" / "review.md", folder)
    assert _may_be_answered(folder.parent / "report.md", folder.parent)


def test_two_files_of_one_name_are_told_apart() -> None:
    root, docs = (
        mod._asks(_edit(f"/work/app/{path}"), "/work/app") for path in ("a.md", "docs/a.md")
    )
    assert root == ("change the file a.md", "修改文件 a.md", "")
    assert docs == ("change the file a.md in docs", "在 docs 里修改文件 a.md", "")


def test_a_tool_nobody_described_needs_a_click() -> None:
    assert mod._asks({"tool_kind": "other", "tool_input": "{}"}, "/work/app") is None


@pytest.mark.parametrize(
    "said",
    [
        "Yes.",
        "yes please",
        "Yeah, go ahead.",
        "OK, do it!",
        "可以",
        "可以，让它做吧",
        "可以让他做吧",
        "好，可以",
        "同意",
        "没问题",
        "没有问题",
        "好的，可以的，谢谢",
        "行，没问题。",
        "我同意",
        "I agree.",
        # In front of a yes these say nothing of their own.
        "Just do it.",
        "Then yes.",
        "Yes, just do it.",
        "Then just go ahead, please.",
        "这个可以",
        "那可以",
        "那就做吧",
        "请批准",
        "可以，那就做吧。",
    ],
)
def test_a_clear_yes(said: str) -> None:
    assert mod.verdict(said) == mod.YES


@pytest.mark.parametrize(
    "said",
    [
        "No.",
        "No, don't",
        "deny it",
        "拒绝",
        "否",
        "不",
        "不行",
        "别做，谢谢",
        "不行，别做。",
        "不行别坐",  # how the service can write it
        "不行别做",
        "不行不行",
        "不要，先别做",
        "别跑了",
        "算了，不用了",
        "这个先不要跑",
        "我不同意",
        "I do not allow it",
        "No, do not do it.",
        "no no no",
        "Don't run it.",
        "No, leave it.",
        "No, not now.",
        "I don't want that.",
        "不要了",
        "算了吧",
        # The voice may always refuse, in any language.
        "Nein, danke",
        "いいえ",
        "Non, merci.",
        "No, don't approve it.",
        "No, do not allow it.",
        "Don't allow it.",
        "不要这个",
        "那不要",
    ],
)
def test_a_clear_no(said: str) -> None:
    assert mod.verdict(said) == mod.NO


@pytest.mark.parametrize(
    "said",
    [
        "",
        "嗯",
        "please",
        "可以，但是别动后端",
        "可以吗",
        "可以？",
        "Approve it?",
        "yes?",
        "可以跑测试但是不要提交",
        "Yes, but not the backend",
        "yes but what does it do",
        "我去做吧",
        "I do it.",
        "OK now",
        "Si oui, vas-y",
        "这个好好的",
        "没问题吧",
        "That's okay.",
        "It's okay",
        "可以了",
        "yes and also push it",
        # They go on, with a condition that is not said yet.
        "Yes, just",
        "Yes, then",
        "OK, just...",
        "Just.",
        "可以，那就……",
        "可以，那",
        "可以，请",
        "同意，这个",
        "好的，那就请",
        "可以是……",
        "同意，是",
        # Another language, where some of these mean something else.
        "Fallo",
        "ja, ja, ja",
        "Ja, bitte",
        "Sí, por favor",
        "Oui, vas-y",
        "Va bene, grazie",
        "はい、お願いします。",
        "許可",
        "네, 허용해 주세요",
        "Да, пожалуйста",
        "İzin ver.",
        "हाँ",
        "হ্যাঁ",
        "Is that okay?",
        "yesterday",
        "不可以，可以",
        "yes no",
        "I said yes to him",
        "いいです。",
        "好。",
        "行",
        "好，谢谢",
        "对",
        "好像不对",
        "Do not deny it.",
        "don't reject it",
        "don't skip it",
        "do not leave it",
        "不拒绝",
        "别不同意",
        "不可以不批准",
        "好，不可以",
    ],
)
def test_anything_more_is_no_answer_to_the_card(said: str) -> None:
    assert mod.verdict(said) == ""


@pytest.mark.parametrize("chinese", [True, False])
def test_no_part_of_the_hint_is_an_answer(chinese: bool) -> None:
    """The microphone can hear it back, whole or the end of it."""
    words = list(mod.hint(chinese)) if chinese else mod.hint(chinese).split()
    for start in range(len(words)):
        for end in range(start, len(words)):
            part = ("" if chinese else " ").join(words[start : end + 1])
            assert mod.verdict(part) == "" and not mod.is_unclear(part), part


def _slot(*cards: dict[str, Any]) -> Any:
    futures: dict[str, Any] = {}
    rows = []
    for n, meta in enumerate(cards):
        futures[f"r{n}"] = asyncio.get_running_loop().create_future()
        cls = json.dumps({**meta, "request_id": f"r{n}"})
        rows.append({"role": "permission", "cls": cls, "meta": {"mid": f"m{n}"}})
    return SimpleNamespace(
        key="chat",
        project="/work/other",
        _approval_futures=futures,
        loaded_messages=lambda: rows,
        _open_card_rows={},
        approval_instance=lambda _rid, row: row["meta"]["mid"],
    )


@pytest.mark.asyncio
async def test_the_oldest_card_goes_first_and_a_hard_one_blocks(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(mod, "open_card_rows", lambda _slot: [])
    slot = _slot(_shell("npm test"), _shell("rm x"))
    card = mod.open_card(slot)
    assert card is not None and (card.request_id, card.request_mid) == ("r0", "m0")
    slot._approval_futures["r0"].set_result("approved")
    assert mod.open_card(slot) is None
    slot._approval_futures["r2"] = asyncio.get_running_loop().create_future()
    slot._approval_futures["r1"].set_result("approved")
    assert mod.open_card(slot) is None, "one with no row says nothing of itself"
    slot = _slot(_shell("npm test"))
    slot._approval_futures["q1"] = asyncio.get_running_loop().create_future()  # a tool's question
    assert mod.open_card(slot) is not None, "and a later one changes nothing"


@pytest.mark.asyncio
async def test_a_file_is_judged_by_the_project_of_the_turn_that_asks(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A pick of another project while a turn runs changes the chat at once, and not the turn."""
    monkeypatch.setattr(mod, "open_card_rows", lambda _slot: [])
    in_turn = {**_edit("/work/app/README.md"), "own_project": "/work/app"}
    card = mod.open_card(_slot(in_turn))
    assert card is not None and card.english == "change the file README.md"
    picked = {**_edit("/work/other/README.md"), "own_project": "/work/app"}
    assert mod.open_card(_slot(picked)) is None, "outside the turn's project"
    assert mod.open_card(_slot(_edit("/work/other/README.md"))) is None, "of no known project"


@pytest.mark.parametrize(
    "said",
    [
        "行不行",
        "好不好",
        "可不可以",
        "是不是",
        "不是不行",
        "没有不同意",
        "不做不行",
        "别不做",
        "不要拒绝",
        "不是不要做",  # I do not say that it may not
        "不是别做",
        "没有不要做",
    ],
)
def test_a_question_without_its_mark_and_a_no_of_a_no_answer_nothing(said: str) -> None:
    assert mod.verdict(said) == ""


@pytest.mark.parametrize("said", ["不是。", "没有", "没"])
def test_the_start_of_a_no_of_a_no_is_asked_about_when_it_stands_alone(said: str) -> None:
    assert mod.verdict(said) == "" and mod.is_unclear(said)


@pytest.mark.parametrize(
    "said",
    ["Okay, Kiro.", "Yes, Kiro", "Go ahead, please, Kiro.", "好的，Kiro。", "可以Kiro", "好，Kiro"],
)
def test_a_yes_with_the_name_behind_it_is_asked_about(said: str) -> None:
    """It is also how a person begins to say something else to the voice."""
    assert mod.verdict(said) == "" and mod.is_unclear(said)


@pytest.mark.parametrize(
    ("said", "means"),
    [
        ("Kiro, yes.", mod.YES),
        ("Kiro，可以。", mod.YES),
        ("Okay, Kiro, go ahead.", mod.YES),  # the name stands in front of a yes here too
        ("Kiro, don't do it.", mod.NO),
        ("No, Kiro.", mod.NO),
        ("不行，Kiro", mod.NO),
        ("Okay, Kiro, don't do it.", ""),
        ("Okay, Kiro, open the mail.", ""),
        ("Kiro", ""),
    ],
)
def test_the_name_in_front_of_an_answer_changes_nothing(said: str, means: str) -> None:
    assert mod.verdict(said) == means and not mod.is_unclear(said)


@pytest.mark.parametrize("asks", [_shell("npm test"), _edit("/p/a.py")])
def test_a_call_not_proven_to_be_the_tasks_own_needs_a_click(asks: dict[str, str]) -> None:
    assert mod._asks(asks, "/p") is not None
    del asks["own_call"]
    assert mod._asks(asks, "/p") is None


def test_a_shell_of_another_computer_needs_a_click() -> None:
    """The sentence does not say so, and a workspace's own shell runs on the guest."""
    assert mod._asks(_shell("npm test"), "") is not None
    assert mod._asks({**_shell("npm test"), "mcp_server": "workspace"}, "") is None
