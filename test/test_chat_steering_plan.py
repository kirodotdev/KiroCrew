"""The per-chat steering list says which steering files one chat receives.

``GET /api/chat/slots/{slot}/steering`` and its plan
(``kiro_crew.steering_plan``): the verdict per harness, the parity with the
Claude Code loader, and the route itself.
"""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from conftest import assert_rejected_without_backtracking
from kiro_crew import steering_plan as plan
from kiro_crew.agent_sdk.provider_identity import PROVIDER_ACP, PROVIDER_CLAUDE_CODE
from kiro_crew.dashboard import chat_handlers
from kiro_crew.dashboard.handlers import chat_steering
from kiro_crew.dashboard.handlers.steering import list_steering_blocking
from kiro_crew.dashboard.state import DashboardState, _ChatSlot

ALWAYS_RULE = "ALWAYS-RULE-5b1e"
MANUAL_RULE = "MANUAL-RULE-9c3a"


def _write(path: Path, body: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(body, encoding="utf-8")
    return path


@pytest.fixture
def home(tmp_path, monkeypatch):
    """An operator home with one ``always`` and one ``manual`` global document."""
    home = tmp_path / "home"
    _write(home / ".kiro" / "steering" / "always.md", f"# Always\n{ALWAYS_RULE}\n")
    _write(
        home / ".kiro" / "steering" / "manual.md",
        f"---\ninclusion: manual\n---\n# Manual\n{MANUAL_RULE}\n",
    )
    _write(
        home / ".kiro" / "agents" / "kirocrew.json",
        json.dumps({"name": "kirocrew", "resources": ["file://.kiro/steering/**/*.md"]}),
    )
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    monkeypatch.setenv("KIRO_HOME", str(home / ".kiro"))
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: home))
    return home


def _verdict(**overrides):
    kwargs = dict(
        provider_type="deepseek",
        native_steering=False,
        project=None,
        agent=None,
        is_member=False,
    )
    kwargs.update(overrides)
    return plan.tree_verdict(**kwargs)


@pytest.mark.parametrize(
    ("overrides", "expected"),
    [
        ({}, (plan.REACHES_NO, plan.REASON_HARNESS_HAS_NO_PATH)),
        (
            {"provider_type": PROVIDER_CLAUDE_CODE, "loaded": plan.LOADER_KEPT},
            (plan.REACHES_YES, ""),
        ),
        (
            {"provider_type": PROVIDER_CLAUDE_CODE, "loaded": plan.LOADER_WITHHELD},
            (plan.REACHES_NO, plan.REASON_INCLUSION_WITHHELD),
        ),
        (
            {"provider_type": PROVIDER_CLAUDE_CODE},
            (plan.REACHES_NO, plan.REASON_NOT_LOADED),
        ),
        (
            {"provider_type": PROVIDER_CLAUDE_CODE, "linked": True},
            (plan.REACHES_NO, plan.REASON_LINK_NOT_ADMITTED),
        ),
        (
            {
                "provider_type": PROVIDER_CLAUDE_CODE,
                "agent": "my-custom-agent",
                "loaded": plan.LOADER_KEPT,
            },
            (plan.REACHES_NO, plan.REASON_CUSTOM_AGENT),
        ),
        (
            {"provider_type": "codex", "loaded": plan.LOADER_KEPT},
            (plan.REACHES_YES, ""),
        ),
        (
            {"provider_type": "codex", "agent": "my-custom-agent", "loaded": plan.LOADER_KEPT},
            (plan.REACHES_NO, plan.REASON_CUSTOM_AGENT),
        ),
        (
            {"provider_type": "kas", "native_steering": True},
            (plan.REACHES_HARNESS, plan.REASON_HARNESS_NATIVE),
        ),
        (
            {"provider_type": PROVIDER_CLAUDE_CODE, "is_member": True},
            (plan.REACHES_BRIEFING, plan.REASON_MEMBER_BRIEFING),
        ),
    ],
)
def test_each_gate_gives_its_verdict(overrides, expected):
    assert _verdict(**overrides) == expected


@pytest.mark.parametrize(("inherits", "reaches"), [(True, "harness"), (False, "no")])
def test_kiro_cli_follows_the_inheritance_answer(monkeypatch, inherits, reaches):
    from kiro_crew import context as ctx

    monkeypatch.setattr(ctx.acp_driver, "inherits_default_resources", lambda _p: inherits)
    assert _verdict(provider_type=PROVIDER_ACP, declared=frozenset())[0] == reaches


def test_kiro_cli_without_inheritance_still_loads_what_the_agent_declares(
    home, tmp_path, monkeypatch
):
    """The shipped agent declares the project tree, so it loads with inheritance off."""
    from kiro_crew import context as ctx

    monkeypatch.setattr(ctx.acp_driver, "inherits_default_resources", lambda _p: False)
    project = tmp_path / "project"
    _write(project / ".kiro" / "steering" / "team.md", "# Team\n")
    rows = plan.chat_steering_plan(
        listed=list_steering_blocking(project)["files"],
        folder_documents=(),
        provider_type=PROVIDER_ACP,
        native_steering=False,
        project=str(project),
        agent="kirocrew",
        is_member=False,
    )
    by_name = {row["name"]: (row["reaches"], row["reason"]) for row in rows}
    assert by_name["team.md"] == (plan.REACHES_HARNESS, plan.REASON_AGENT_RESOURCES)
    assert by_name["always.md"] == (plan.REACHES_NO, plan.REASON_INHERITANCE_OFF)


def test_a_declared_target_matches_a_listed_file_under_a_prefixed_project(
    home, tmp_path, monkeypatch
):
    """A project directory spelled ``\\\\?\\`` resolves prefixed on both the declared
    set and the listed file; both are spelled plain, so the file still reads as one
    the agent spec declares."""
    from kiro_crew import context as ctx

    monkeypatch.setattr(ctx.acp_driver, "inherits_default_resources", lambda _p: False)
    project = tmp_path / "project"
    team = _write(project / ".kiro" / "steering" / "team.md", "# Team\n")
    real_resolve = Path.resolve
    target = real_resolve(team)

    def prefixed_team(self, strict=False):
        out = real_resolve(self, strict=strict)
        return Path("\\\\?\\" + str(out)) if out == target else out

    listed = list_steering_blocking(project)["files"]
    monkeypatch.setattr(Path, "resolve", prefixed_team)
    assert plan.declared_steering_targets("kirocrew", str(project)) >= {target}
    rows = plan.chat_steering_plan(
        listed=listed,
        folder_documents=(),
        provider_type=PROVIDER_ACP,
        native_steering=False,
        project=str(project),
        agent="kirocrew",
        is_member=False,
    )
    by_name = {row["name"]: (row["reaches"], row["reason"]) for row in rows}
    assert by_name["team.md"] == (plan.REACHES_HARNESS, plan.REASON_AGENT_RESOURCES)


def test_a_file_uri_spelled_absolute_resource_is_a_declared_target(home, tmp_path):
    """``file:///C:/...``, what ``Path.as_uri()`` writes on Windows, names its own folder."""
    rule = _write(tmp_path / "abs-rules" / "abs.md", "# Abs\n")
    glob = "file:///" + (tmp_path / "abs-rules").as_posix().lstrip("/") + "/*.md"
    _write(
        home / ".kiro" / "agents" / "kirocrew.json",
        json.dumps({"name": "kirocrew", "resources": [glob]}),
    )
    assert plan.declared_steering_targets("kirocrew", None) == frozenset({rule.resolve()})


def test_a_project_agent_spec_makes_kiro_cli_verdicts_unknown(home, tmp_path, monkeypatch):
    """kiro-cli serves the project's spec of that name, which this plan does not read."""
    from kiro_crew import context as ctx

    monkeypatch.setattr(ctx.acp_driver, "inherits_default_resources", lambda _p: False)
    project = tmp_path / "project"
    _write(project / ".kiro" / "steering" / "team.md", "# Team\n")
    _write(project / ".kiro" / "agents" / "kirocrew.json", json.dumps({"name": "kirocrew"}))
    rows = plan.chat_steering_plan(
        listed=list_steering_blocking(project)["files"],
        folder_documents=(),
        provider_type=PROVIDER_ACP,
        native_steering=False,
        project=str(project),
        agent="kirocrew",
        is_member=False,
    )
    assert {(r["reaches"], r["reason"]) for r in rows} == {
        (plan.REACHES_HARNESS, plan.REASON_AGENT_SPEC_UNREAD)
    }


def _claude_rows(project: Path | None) -> list[dict[str, str]]:
    """The rows a default-agent Claude Code chat gets, fed as the route feeds them."""
    from kiro_crew.context_assembly.agent_spec import steering_resource_documents

    key = str(project) if project else None
    return plan.chat_steering_plan(
        listed=list_steering_blocking(project)["files"],
        folder_documents=(),
        loader_documents=[
            (str(p), resolved, body is not None)
            for p, resolved, body in steering_resource_documents(key)
        ],
        provider_type=PROVIDER_CLAUDE_CODE,
        native_steering=False,
        project=key,
        agent=None,
        is_member=False,
    )


def test_claude_code_verdicts_match_what_its_loader_sends(home):
    """Parity: every ``yes`` file's body is in the load, and no other file's is."""
    from kiro_crew.context import _load_steering_resources

    loaded = _load_steering_resources(None)
    by_name = {row["name"]: row for row in _claude_rows(None)}
    assert by_name["always.md"]["reaches"] == plan.REACHES_YES
    assert by_name["manual.md"]["reaches"] == plan.REACHES_NO
    assert ALWAYS_RULE in loaded
    assert MANUAL_RULE not in loaded


def test_claude_code_lists_a_project_agents_md_it_loads(home, tmp_path):
    """The load reads the project's ``AGENTS.md`` too, outside the steering trees."""
    from kiro_crew.context import _load_steering_resources

    project = tmp_path / "project"
    _write(project / "AGENTS.md", "# Repo rules\nAGENTS-RULE-2c4d\n")
    assert "AGENTS-RULE-2c4d" in _load_steering_resources(str(project))
    row = next(r for r in _claude_rows(project) if r["name"] == "AGENTS.md")
    assert (row["source"], row["reaches"]) == ("agent", plan.REACHES_YES)


def test_claude_code_judges_a_project_link_as_its_loader_does(home, tmp_path):
    """A link the Steering tab will not read still gets the loader's own answer."""
    from kiro_crew.context import _load_steering_resources

    project = tmp_path / "project"
    steering = project / ".kiro" / "steering"
    steering.mkdir(parents=True)
    linked_rule = "LINKED-RULE-7d2f"
    linked_manual = "LINKED-MANUAL-4e8b"
    (steering / "rules.md").symlink_to(
        _write(project / "docs" / "rules.md", f"# R\n{linked_rule}\n")
    )
    (steering / "later.md").symlink_to(
        _write(project / "docs" / "later.md", f"---\ninclusion: manual\n---\n{linked_manual}\n")
    )
    loaded = _load_steering_resources(str(project))
    by_name = {row["name"]: row for row in _claude_rows(project)}
    assert linked_rule in loaded
    assert (by_name["rules.md"]["reaches"], by_name["rules.md"]["applies"]) == ("yes", "always")
    assert linked_manual not in loaded
    assert by_name["later.md"]["reaches"] == plan.REACHES_NO


def test_a_folder_document_is_listed_once_as_delivered():
    listed = [{"name": "style.md", "path": "~/.kiro/steering/style.md", "source": "user"}]
    rows = plan.chat_steering_plan(
        listed=listed,
        folder_documents=("~/.kiro/steering/style.md", "~/standards/own.md"),
        provider_type="deepseek",
        native_steering=False,
        project=None,
        agent=None,
        is_member=False,
    )
    assert [(r["name"], r["source"], r["reaches"]) for r in rows] == [
        ("style.md", "global", "yes"),
        ("own.md", "folder", "yes"),
    ]


def test_a_folder_document_the_section_cap_leaves_out_is_not_included(home, tmp_path, monkeypatch):
    """The verdicts follow the bounded section the turn renders, not the collection."""
    from kiro_crew import context as ctx
    from kiro_crew.folder_steering import SteeringCollection

    monkeypatch.setattr(chat_steering, "_resolved_agent", lambda *_a: ("kirocrew", False))
    root = tmp_path / "standards"
    cap = ctx._resolve_caps(None).steering
    # The collection is stubbed: this pins the section-cap verdicts, not the collector.
    documents = [(str(root / "a.md"), "a" * (cap + 500)), (str(root / "b.md"), "small")]
    monkeypatch.setattr(
        ctx, "collect_folder_steering", lambda *_a, **_k: SteeringCollection(documents=documents)
    )
    rows = chat_steering._plan_blocking(
        _ChatSlot("main"), "main", None, (str(root),), "codex", False
    )
    by_name = {r["name"]: (r["reaches"], r["reason"]) for r in rows if r["source"] == "folder"}
    assert by_name["a.md"] == (plan.REACHES_YES, "")
    assert by_name["b.md"] == (plan.REACHES_NO, plan.REASON_FOLDER_CAP)


def test_a_member_chat_leaves_its_folder_guides_to_the_briefing(home, tmp_path, monkeypatch):
    """The member envelope decides folder guides, so no row claims the section cap."""
    from kiro_crew import context as ctx
    from kiro_crew.folder_steering import SteeringCollection

    root = tmp_path / "standards"
    cap = ctx._resolve_caps(None).steering
    documents = [(str(root / "a.md"), "a" * (cap + 500)), (str(root / "b.md"), "small")]
    monkeypatch.setattr(
        ctx, "collect_folder_steering", lambda *_a, **_k: SteeringCollection(documents=documents)
    )
    slot = _ChatSlot("main")
    slot.mode, slot.agent = "member", "mate"
    rows = chat_steering._plan_blocking(slot, "main", None, (str(root),), "codex", False)
    assert {(r["reaches"], r["reason"]) for r in rows if r["source"] == "folder"} == {
        (plan.REACHES_BRIEFING, plan.REASON_MEMBER_BRIEFING)
    }


def test_the_folder_skips_what_the_launch_record_delivers(home, tmp_path, monkeypatch):
    """A kiro-cli chat with inheritance off skips its launch record's guides, as the turn does."""
    from kiro_crew import context as ctx
    from kiro_crew.folder_steering import SteeringCollection

    seen: dict = {}

    def collect(*_a, **kwargs):
        seen.update(kwargs)
        return SteeringCollection(documents=[])

    monkeypatch.setattr(ctx.acp_driver, "inherits_default_resources", lambda _p: False)
    monkeypatch.setattr(ctx, "collect_folder_steering", collect)
    monkeypatch.setattr(chat_steering, "_resolved_agent", lambda *_a: ("kirocrew", False))
    launched = (str(tmp_path / "standards" / "a.md"),)
    chat_steering._plan_blocking(
        _ChatSlot("main"), "main", None, (str(tmp_path),), PROVIDER_ACP, False, launched
    )
    assert (seen["skip_delivered_roots"], tuple(seen["delivered_sources"])) == (False, launched)


def test_a_chat_with_no_project_reads_the_provider_working_directory(monkeypatch):
    """The turn builds context in the provider's cwd; the agent keeps the slot's project."""
    import kiro_crew.agent_sdk as agent_sdk

    live = SimpleNamespace(
        native_context_documents={"/w/guide.md": ""}, cwd="/w", loads_project_memory=False
    )
    monkeypatch.setattr(agent_sdk, "context_provider_of", lambda value: value)
    seen: dict = {}

    def plan_blocking(*args, **kwargs):
        seen["args"], seen["kwargs"] = args, kwargs
        return []

    monkeypatch.setattr(chat_steering, "_plan_blocking", plan_blocking)
    chat_steering._plan_for_provider(live, _ChatSlot("main"), "main", None, (), "acp", False)
    assert seen["args"][2] == "/w"
    assert seen["args"][6] == ("/w/guide.md",)
    assert seen["kwargs"] == {
        "binding_project": None,
        "loads_project_memory": False,
        "local_memory_held": None,
        "user_memory_loaded": frozenset(),
        "claude_config_dir": None,
    }


def test_a_tree_file_the_folder_cap_cuts_says_so():
    listed = [{"name": "style.md", "path": "~/.kiro/steering/style.md", "source": "user"}]
    rows = plan.chat_steering_plan(
        listed=listed,
        folder_documents=(),
        folder_cut=("~/.kiro/steering/style.md",),
        provider_type="deepseek",
        native_steering=False,
        project=None,
        agent=None,
        is_member=False,
    )
    assert [(r["name"], r["reaches"], r["reason"]) for r in rows] == [
        ("style.md", plan.REACHES_NO, plan.REASON_FOLDER_CAP)
    ]


def _config(monkeypatch, backend: str, kiro_agent: str = "kirocrew") -> None:
    """A cold slot on *backend* whose turns resolve to *kiro_agent*."""
    import kiro_crew.session_agent_selection as selection

    monkeypatch.setattr(
        chat_handlers.KiroCrewConfig,
        "load",
        lambda: SimpleNamespace(
            agent=SimpleNamespace(acp_backend=backend, member_acp_backend=""), agents={}
        ),
    )
    monkeypatch.setattr(
        selection,
        "resolve_session_agent_bindings",
        lambda *_a, **_k: SimpleNamespace(
            kiro_agent=kiro_agent, execution_context=None, selection_kind="", resolved_alias=""
        ),
    )


def _state(slot: _ChatSlot) -> DashboardState:
    state = MagicMock(spec=DashboardState)
    state._slots = {slot.key: slot}
    state.sessions = MagicMock()
    state.sessions.get_provider = MagicMock(return_value=None)
    return state


async def _get(state: DashboardState, slot: str, app_name: str = "") -> tuple[int, dict]:
    app = web.Application()
    app["state"] = state

    @web.middleware
    async def as_app(request, handler):
        if app_name:
            request["app"] = app_name
        return await handler(request)

    app.middlewares.append(as_app)
    app.router.add_get("/api/chat/slots/{slot}/steering", chat_steering.api_chat_slot_steering)
    async with TestClient(TestServer(app)) as client:
        resp = await client.get(f"/api/chat/slots/{slot}/steering")
        return resp.status, await resp.json()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("backend", "reaches", "reason"),
    [
        ("codex", "yes", ""),
        ("opencode", "yes", ""),
        ("pi", "yes", ""),
        ("deepseek", "no", "harness_has_no_path"),
    ],
)
async def test_a_cold_chat_lists_global_steering_as_its_harness_receives_it(
    home, monkeypatch, backend, reaches, reason
):
    """The route answers for a cold chat on the harness it would start on: Crew's
    steering load reaches Codex, OpenCode and Pi, and DeepSeek has no path for the trees."""
    _config(monkeypatch, backend)
    status, data = await _get(_state(_ChatSlot("main")), "main")
    assert status == 200
    assert data["provider"] == backend
    row = next(r for r in data["files"] if r["name"] == "always.md")
    # The display path uses the host's own separator.
    assert Path(row.pop("path")) == Path("~/.kiro/steering/always.md")
    assert row == {
        "name": "always.md",
        "source": "global",
        "applies": "always",
        "reaches": reaches,
        "reason": reason,
        "switch": "none",
    }


@pytest.mark.asyncio
async def test_a_codex_chat_does_not_list_the_project_agents_md(home, tmp_path, monkeypatch):
    """Codex reads the project's ``AGENTS.md`` itself, so Crew's load and the list
    leave it out; on Claude Code the load sends it and the list names it."""
    project = tmp_path / "project"
    _write(project / "AGENTS.md", "# Agents\n")
    for backend, listed in (("codex", False), ("claude", True)):
        _config(monkeypatch, backend)
        slot = _ChatSlot("main")
        slot.project = str(project)
        status, data = await _get(_state(slot), "main")
        assert status == 200
        names = {r["name"] for r in data["files"] if r["source"] == "agent"}
        assert ("AGENTS.md" in names) is listed, backend


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("envelope", "memory", "listed"),
    [
        pytest.param("default", "@../AGENTS.md\n", False, id="imported"),
        pytest.param("excluded", "@../AGENTS.md\n", True, id="excluded-path"),
        pytest.param("none", "@../AGENTS.md\n", True, id="not-started"),
        pytest.param(None, "@../AGENTS.md\n", True, id="no-provider"),
        pytest.param("default", "# Notes\n", True, id="no-import"),
        pytest.param("default", "`see @../AGENTS.md here`\n", True, id="code-span"),
    ],
)
async def test_a_claude_chat_lists_the_project_agents_md_as_its_load_sends_it(
    home, tmp_path, monkeypatch, envelope, memory, listed
):
    """The list follows the load: a live Claude Code session that loads the project's
    memory files, whose ``.claude/CLAUDE.md`` imports ``AGENTS.md``, gets no Crew copy
    and no row; without both facts the load sends it and the list names it."""
    from test_folder_steering_provider_dedup import _claude_provider

    project = tmp_path / "project"
    _write(project / "AGENTS.md", "# Agents\n")
    _write(project / ".claude" / "CLAUDE.md", memory)
    _config(monkeypatch, "claude")
    slot = _ChatSlot("main")
    slot.project = str(project)
    state = _state(slot)
    if envelope is not None:
        state.sessions.get_provider.return_value = _claude_provider(project, envelope)
    status, data = await _get(state, "main")
    assert status == 200
    names = {r["name"] for r in data["files"] if r["source"] == "agent"}
    assert ("AGENTS.md" in names) is listed


@pytest.mark.asyncio
async def test_the_claude_gate_judges_the_template_the_turn_resolves(home, monkeypatch):
    """An empty slot pick runs on the configured default template, as the turn does."""
    _config(monkeypatch, "claude", kiro_agent="my-custom-agent")
    status, data = await _get(_state(_ChatSlot("main")), "main")
    assert status == 200
    row = next(r for r in data["files"] if r["name"] == "always.md")
    assert (row["reaches"], row["reason"]) == ("no", "custom_agent")


@pytest.mark.asyncio
async def test_a_channel_linked_chat_lists_its_own_project(home, tmp_path, monkeypatch):
    """Its session key (``slack:<ts>``) names no slot, so the project comes from the slot."""
    _config(monkeypatch, "codex")
    project = tmp_path / "project"
    _write(project / ".kiro" / "steering" / "team.md", "# Team\n")
    slot = _ChatSlot("slack_1700000000.000100")
    slot.linked_session_key = "slack:1700000000.000100"
    slot.project = str(project)
    status, data = await _get(_state(slot), slot.key)
    assert status == 200
    assert ("team.md", "project") in {(r["name"], r["source"]) for r in data["files"]}


@pytest.mark.asyncio
async def test_an_app_cannot_read_a_slot_it_does_not_own(home):
    status, _data = await _get(_state(_ChatSlot("main")), "main", app_name="some-app")
    assert status == 404


def test_a_listed_file_the_folder_carries_in_a_cold_kiro_cli_chat_is_not_switchable(
    home, tmp_path, monkeypatch
):
    """With no launch record the folder carries a tree file kiro-cli loads as well."""
    from kiro_crew import context as ctx

    monkeypatch.setattr(ctx.acp_driver, "inherits_default_resources", lambda _p: True)
    listed = list_steering_blocking(None)["files"]
    path = next(e["path"] for e in listed if e["name"] == "always.md")
    rows = plan.chat_steering_plan(
        listed=listed,
        folder_documents=(path,),
        provider_type=PROVIDER_ACP,
        native_steering=False,
        project=None,
        agent="kirocrew",
        is_member=False,
    )
    row = next(r for r in rows if r["name"] == "always.md")
    assert (row["reaches"], row["switch"]) == (plan.REACHES_YES, plan.SWITCH_NONE)


def test_a_stored_switch_off_does_not_change_the_cap_on_a_harness_that_ignores_it(
    home, tmp_path, monkeypatch
):
    """On kiro-cli the turn renders every folder document, so the list's cap does too."""
    from kiro_crew import context as ctx
    from kiro_crew import steering_off
    from kiro_crew.folder_steering import SteeringCollection

    monkeypatch.setattr(ctx.acp_driver, "inherits_default_resources", lambda _p: False)
    monkeypatch.setattr(chat_steering, "_resolved_agent", lambda *_a: ("kirocrew", False))
    root = tmp_path / "standards"
    cap = ctx._resolve_caps(None).steering
    documents = [(str(root / "a.md"), "a" * (cap + 500)), (str(root / "b.md"), "small")]
    monkeypatch.setattr(
        ctx, "collect_folder_steering", lambda *_a, **_k: SteeringCollection(documents=documents)
    )
    stored = frozenset({str((root / "a.md").resolve())})
    monkeypatch.setattr(steering_off, "steering_off_for", lambda _key: stored)
    rows = chat_steering._plan_blocking(
        _ChatSlot("main"), "main", None, (str(root),), PROVIDER_ACP, False
    )
    by_name = {r["name"]: (r["reaches"], r["reason"]) for r in rows if r["source"] == "folder"}
    assert by_name["a.md"] == (plan.REACHES_YES, "")
    assert by_name["b.md"] == (plan.REACHES_NO, plan.REASON_FOLDER_CAP)


@pytest.mark.parametrize(
    ("provider_type", "native_steering"),
    [("codex", False), (PROVIDER_CLAUDE_CODE, False), (PROVIDER_ACP, False), (PROVIDER_ACP, True)],
)
def test_no_folder_row_is_switchable_on_any_harness(
    home, tmp_path, monkeypatch, provider_type, native_steering
):
    """A folder over the project root carries AGENTS.md, which Codex and kiro-cli load
    themselves, so Crew's copy is not the only sender: no folder row offers a switch."""
    from kiro_crew import context as ctx

    monkeypatch.setattr(ctx.acp_driver, "inherits_default_resources", lambda _p: True)
    project = tmp_path / "project"
    agents_md = _write(project / "AGENTS.md", "# Agents\n")
    own = _write(tmp_path / "standards" / "own.md", "# Own\n")
    rows = plan.chat_steering_plan(
        listed=[],
        folder_documents=("~/project/AGENTS.md", "~/standards/own.md"),
        folder_resolved={
            "~/project/AGENTS.md": str(agents_md.resolve()),
            "~/standards/own.md": str(own.resolve()),
        },
        provider_type=provider_type,
        native_steering=native_steering,
        project=str(project),
        agent=None,
        is_member=False,
        steering_off=frozenset({str(own.resolve())}),
    )
    assert {r["name"]: (r["reaches"], r["switch"]) for r in rows} == {
        "AGENTS.md": (plan.REACHES_YES, plan.SWITCH_NONE),
        "own.md": (plan.REACHES_YES, plan.SWITCH_NONE),
    }


def test_only_crew_s_own_claude_code_load_offers_a_switch(home, monkeypatch):
    """Codex runs the same load but is not offered the switch, and kiro-cli loads the
    trees itself: no switch on either."""
    from kiro_crew import context as ctx
    from kiro_crew.context_assembly.agent_spec import steering_resource_documents

    monkeypatch.setattr(ctx.acp_driver, "inherits_default_resources", lambda _p: True)
    listed = list_steering_blocking(None)["files"]
    loader = [(str(p), r, b is not None) for p, r, b in steering_resource_documents(None)]
    switch = {}
    for provider_type in (PROVIDER_CLAUDE_CODE, "codex", PROVIDER_ACP):
        rows = plan.chat_steering_plan(
            listed=listed,
            folder_documents=(),
            loader_documents=loader if provider_type != PROVIDER_ACP else (),
            provider_type=provider_type,
            native_steering=False,
            project=None,
            agent=None,
            is_member=False,
        )
        switch[provider_type] = next(r for r in rows if r["name"] == "always.md")["switch"]
    assert switch == {
        PROVIDER_CLAUDE_CODE: plan.SWITCH_ON,
        "codex": plan.SWITCH_NONE,
        PROVIDER_ACP: plan.SWITCH_UNAVAILABLE,
    }


def test_a_prefixed_resolve_of_a_listed_file_still_matches_the_load(home, monkeypatch):
    """A listing entry whose resolve keeps Windows' ``\\\\?\\`` prefix is the same
    document the load admits and the same switch the chat stored: loaded, and off."""
    from kiro_crew import context as ctx
    from kiro_crew.context_assembly.agent_spec import steering_resource_documents

    monkeypatch.setattr(ctx.acp_driver, "inherits_default_resources", lambda _p: True)
    always = home / ".kiro" / "steering" / "always.md"
    listed = list_steering_blocking(None)["files"]
    loader = [(str(p), r, b is not None) for p, r, b in steering_resource_documents(None)]
    real_resolve = Path.resolve
    target = real_resolve(always)

    def prefixed_always(self, strict=False):
        out = real_resolve(self, strict=strict)
        return Path("\\\\?\\" + str(out)) if out == target else out

    monkeypatch.setattr(Path, "resolve", prefixed_always)
    rows = plan.chat_steering_plan(
        listed=listed,
        folder_documents=(),
        loader_documents=loader,
        provider_type=PROVIDER_CLAUDE_CODE,
        native_steering=False,
        project=None,
        agent=None,
        is_member=False,
        steering_off=frozenset({str(target)}),
    )
    row = next(r for r in rows if r["name"] == "always.md")
    assert (row["reaches"], row["switch"], row["resolved"]) == (
        plan.REACHES_NO,
        plan.SWITCH_OFF,
        str(target),
    )


def test_a_loader_file_the_folder_also_sends_offers_no_switch(home, tmp_path):
    """The project AGENTS.md in both Crew's Claude Code load and a folder over the project
    root: switching off the load's copy would leave the folder's, so no switch."""
    project = tmp_path / "project"
    agents_md = _write(project / "AGENTS.md", "# Agents\n").resolve()
    rows = plan.chat_steering_plan(
        listed=[],
        folder_documents=("~/project/AGENTS.md",),
        folder_resolved={"~/project/AGENTS.md": str(agents_md)},
        loader_documents=[("~/project/AGENTS.md", agents_md, True)],
        provider_type=PROVIDER_CLAUDE_CODE,
        native_steering=False,
        project=str(project),
        agent=None,
        is_member=False,
    )
    assert [(r["name"], r["source"], r["reaches"], r["switch"]) for r in rows] == [
        ("AGENTS.md", "folder", plan.REACHES_YES, plan.SWITCH_NONE)
    ]


def test_a_file_outside_the_two_trees_offers_no_switch(home, tmp_path):
    """Claude Code loads ``~/.claude/CLAUDE.md`` by itself, so neither the load's own
    row for it nor a tree link that resolves to it can switch it off."""
    claude_md = _write(home / ".claude" / "CLAUDE.md", "# Native\n").resolve()
    (home / ".kiro" / "steering" / "alias.md").symlink_to(claude_md)
    listed = list_steering_blocking(None)["files"]
    always = (home / ".kiro" / "steering" / "always.md").resolve()
    rows = plan.chat_steering_plan(
        listed=listed,
        folder_documents=(),
        loader_documents=[
            ("~/.kiro/steering/always.md", always, True),
            ("~/.kiro/steering/alias.md", claude_md, True),
            ("~/.claude/CLAUDE.md", claude_md, True),
        ],
        provider_type=PROVIDER_CLAUDE_CODE,
        native_steering=False,
        project=None,
        agent=None,
        is_member=False,
    )
    switch = {r["name"]: r["switch"] for r in rows}
    assert switch["always.md"] == plan.SWITCH_ON
    assert switch["alias.md"] == plan.SWITCH_NONE
    assert all(s == plan.SWITCH_NONE for n, s in switch.items() if n not in ("always.md",))


def test_a_tree_root_that_links_elsewhere_offers_no_switch(home, tmp_path):
    """A project ``.kiro/steering`` that is itself a link to ``~/.claude``: the
    ``CLAUDE.md`` Claude Code loads by itself must not read as in-tree."""
    claude_dir = home / ".claude"
    claude_md = _write(claude_dir / "CLAUDE.md", "# Native\n").resolve()
    project = tmp_path / "project"
    (project / ".kiro").mkdir(parents=True)
    (project / ".kiro" / "steering").symlink_to(claude_dir, target_is_directory=True)
    rows = plan.chat_steering_plan(
        listed=[
            {
                "name": "CLAUDE.md",
                "path": "~/project/.kiro/steering/CLAUDE.md",
                "source": "workspace",
                "rel": "CLAUDE.md",
            }
        ],
        folder_documents=(),
        loader_documents=[("~/project/.kiro/steering/CLAUDE.md", claude_md, True)],
        provider_type=PROVIDER_CLAUDE_CODE,
        native_steering=False,
        project=str(project),
        agent=None,
        is_member=False,
    )
    assert [(r["name"], r["switch"]) for r in rows] == [("CLAUDE.md", plan.SWITCH_NONE)]


def test_a_file_the_load_withholds_offers_no_switch(home):
    """A ``manual`` file the Claude Code load reads but does not send reaches no turn,
    so the row keeps its own reason and offers no switch to turn it off."""
    from kiro_crew.context_assembly.agent_spec import steering_resource_documents

    rows = plan.chat_steering_plan(
        listed=list_steering_blocking(None)["files"],
        folder_documents=(),
        loader_documents=[
            (str(p), r, b is not None) for p, r, b in steering_resource_documents(None)
        ],
        provider_type=PROVIDER_CLAUDE_CODE,
        native_steering=False,
        project=None,
        agent=None,
        is_member=False,
    )
    manual = next(r for r in rows if r["name"] == "manual.md")
    assert (manual["reaches"], manual["reason"], manual["switch"]) == (
        plan.REACHES_NO,
        plan.REASON_INCLUSION_WITHHELD,
        plan.SWITCH_NONE,
    )


def test_a_tree_file_a_claude_memory_file_links_to_offers_no_switch(home, tmp_path):
    """A project ``CLAUDE.md`` that links to a tree file: Claude Code reads that file
    by itself, so removing Crew's copy would not hold and no switch is offered."""
    from kiro_crew.context_assembly.agent_spec import steering_resource_documents

    project = tmp_path / "project"
    style = _write(project / ".kiro" / "steering" / "style.md", "# Style\n")
    (project / "CLAUDE.md").symlink_to(style)
    rows = plan.chat_steering_plan(
        listed=list_steering_blocking(str(project))["files"],
        folder_documents=(),
        loader_documents=[
            (str(p), r, b is not None) for p, r, b in steering_resource_documents(str(project))
        ],
        provider_type=PROVIDER_CLAUDE_CODE,
        native_steering=False,
        project=str(project),
        agent=None,
        is_member=False,
    )
    switch = {r["name"]: r["switch"] for r in rows if r["source"] != "agent"}
    assert switch["style.md"] == plan.SWITCH_NONE
    assert switch["always.md"] == plan.SWITCH_ON


def test_a_relocated_claude_config_dir_memory_link_offers_no_switch(home, tmp_path, monkeypatch):
    """``CLAUDE_CONFIG_DIR`` moves the user memory file; a ``CLAUDE.md`` there that
    links to a tree file makes Claude Code read that file by itself."""
    from kiro_crew.context_assembly.agent_spec import steering_resource_documents

    config_dir = tmp_path / "claude-config"
    config_dir.mkdir()
    (config_dir / "CLAUDE.md").symlink_to(home / ".kiro" / "steering" / "always.md")
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(config_dir))
    rows = plan.chat_steering_plan(
        listed=list_steering_blocking(None)["files"],
        folder_documents=(),
        loader_documents=[
            (str(p), r, b is not None) for p, r, b in steering_resource_documents(None)
        ],
        provider_type=PROVIDER_CLAUDE_CODE,
        native_steering=False,
        project=None,
        agent=None,
        is_member=False,
    )
    always = next(r for r in rows if r["name"] == "always.md")
    assert always["switch"] == plan.SWITCH_NONE


def test_a_profile_chats_own_memory_import_offers_no_switch(home, tmp_path, monkeypatch):
    """A harness profile's ``CLAUDE.md`` imports a tree file: the profile chat reads it
    by itself, so no switch is offered there, though the gateway's own has no import."""
    from types import SimpleNamespace

    from kiro_crew.context_assembly.agent_spec import steering_resource_documents
    from kiro_crew.dashboard.handlers.chat_steering import _claude_config_dir_of

    monkeypatch.delenv("CLAUDE_CONFIG_DIR", raising=False)
    profile_dir = tmp_path / "cc-work"
    _write(profile_dir / "CLAUDE.md", "@~/.kiro/steering/always.md\n")
    live = SimpleNamespace(_extra_env={"CLAUDE_CONFIG_DIR": str(profile_dir)})
    chosen = _claude_config_dir_of(live, "dashboard:main")
    assert chosen == str(profile_dir)
    rows = plan.chat_steering_plan(
        listed=list_steering_blocking(None)["files"],
        folder_documents=(),
        loader_documents=[
            (str(p), r, b is not None) for p, r, b in steering_resource_documents(None)
        ],
        provider_type=PROVIDER_CLAUDE_CODE,
        native_steering=False,
        project=None,
        agent=None,
        is_member=False,
        claude_config_dir=chosen,
    )
    always = next(r for r in rows if r["name"] == "always.md")
    assert always["switch"] == plan.SWITCH_NONE


def _claude_code_switches(project: Path) -> dict[str, str]:
    """The ``switch`` per listed tree file for a Claude Code chat on *project*."""
    from kiro_crew.context_assembly.agent_spec import steering_resource_documents

    rows = plan.chat_steering_plan(
        listed=list_steering_blocking(str(project))["files"],
        folder_documents=(),
        loader_documents=[
            (str(p), r, b is not None) for p, r, b in steering_resource_documents(str(project))
        ],
        provider_type=PROVIDER_CLAUDE_CODE,
        native_steering=False,
        project=str(project),
        agent=None,
        is_member=False,
    )
    return {r["name"]: r["switch"] for r in rows if r["source"] != "agent"}


def test_a_tree_file_a_claude_memory_file_imports_offers_no_switch(home, tmp_path, monkeypatch):
    """A project ``CLAUDE.md`` that imports a tree file with ``@path``: Claude Code
    reads that file by itself, so no switch is offered; other files keep theirs."""
    monkeypatch.delenv("CLAUDE_CONFIG_DIR", raising=False)
    project = tmp_path / "project"
    _write(project / ".kiro" / "steering" / "style.md", "# Style\n")
    _write(project / "CLAUDE.md", "# Project\n\n@.kiro/steering/style.md\n")
    switch = _claude_code_switches(project)
    assert switch["style.md"] == plan.SWITCH_NONE
    assert switch["always.md"] == plan.SWITCH_ON


@pytest.mark.parametrize(
    ("memory", "name", "expected"),
    [
        pytest.param(
            {".claude/CLAUDE.md": "@~/.kiro/steering/always.md\n"},
            "always.md",
            plan.SWITCH_NONE,
            id="home-import",
        ),
        pytest.param(
            {
                "project/CLAUDE.md": "See @notes/team.md\n",
                "project/notes/team.md": "@../.kiro/steering/style.md\n",
            },
            "style.md",
            plan.SWITCH_NONE,
            id="two-hops-relative-to-importer",
        ),
        pytest.param(
            {"project/CLAUDE.md": "```\n@.kiro/steering/style.md\n```\n"},
            "style.md",
            plan.SWITCH_ON,
            id="fenced-block",
        ),
        pytest.param(
            {"project/CLAUDE.md": "Write `@.kiro/steering/style.md` to import it.\n"},
            "style.md",
            plan.SWITCH_ON,
            id="backtick-quoted",
        ),
        pytest.param(
            {"project/CLAUDE.md": "Run `see @.kiro/steering/style.md now` to import it.\n"},
            "style.md",
            plan.SWITCH_ON,
            id="inside-a-code-span",
        ),
        pytest.param(
            {
                "project/CLAUDE.md": "@a.md\n",
                "project/a.md": "@CLAUDE.md\n@b.md\n",
                "project/b.md": "@a.md\n@.kiro/steering/style.md\n",
            },
            "style.md",
            plan.SWITCH_NONE,
            id="cycle",
        ),
    ],
)
def test_claude_memory_imports_follow_claude_codes_rules(
    home, tmp_path, monkeypatch, memory, name, expected
):
    """``~/`` reaches the home, a nested import resolves against its own file, an
    ``@path`` in a fenced block, quoted in backticks or anywhere inside an inline code
    span is not an import, and a cycle ends."""
    monkeypatch.delenv("CLAUDE_CONFIG_DIR", raising=False)
    project = tmp_path / "project"
    _write(project / ".kiro" / "steering" / "style.md", "# Style\n")
    for rel, body in memory.items():
        _write((tmp_path if rel.startswith("project/") else home) / rel, body)
    assert _claude_code_switches(project)[name] == expected


def test_a_credential_file_an_import_names_is_never_read(home):
    """An ``@path`` can name a credential file; the scan reads through the
    sensitive-path gate, so that file's text is never scanned."""
    credential = _write(home / ".aws" / "notes.md", "@config\n")
    assert list(plan._claude_imports([credential])) == []


def test_an_import_target_the_path_gate_refuses_is_not_counted(home, tmp_path, monkeypatch):
    """An import's target is file text, so it passes the path gate before any stat;
    on Windows that gate keeps a UNC target from an SMB lookup of its host."""
    monkeypatch.delenv("CLAUDE_CONFIG_DIR", raising=False)
    project = tmp_path / "project"
    credential = _write(home / ".aws" / "config", "[default]\n")
    notes = _write(home / "notes.md", "# Notes\n")
    _write(project / "CLAUDE.md", "@~/.aws/config\n@~/notes.md\n")
    found = plan._claude_memory_targets(str(project))
    assert notes.resolve() in found
    assert credential.resolve() not in found


def test_the_import_walk_judges_a_bounded_number_of_targets(home, tmp_path, monkeypatch):
    """A memory file's text sets how many targets the walk would judge, so the walk
    stops at its cap: later imports are not followed and nothing more is checked."""
    monkeypatch.delenv("CLAUDE_CONFIG_DIR", raising=False)
    # raising=False: without the cap the count below fails, not this patch.
    monkeypatch.setattr(plan, "_CLAUDE_IMPORT_TARGETS", 3, raising=False)
    judged: list[str] = []
    gate = plan.validate_file_path

    def counting(raw: str, **kwargs):
        judged.append(raw)
        return gate(raw, **kwargs)

    monkeypatch.setattr(plan, "validate_file_path", counting)
    project = tmp_path / "project"
    for name in ("a", "b", "c", "d"):
        _write(project / f"{name}.md", "# Note\n")
    _write(project / "CLAUDE.md", "@a.md @b.md @c.md @d.md\n" + "@a.md " * 1000 + "\n")
    found = plan._claude_memory_targets(str(project))
    assert len(judged) == 3
    assert (project / "c.md").resolve() in found
    assert (project / "d.md").resolve() not in found


@pytest.mark.parametrize(
    "build_pump",
    # Three backticks a unit: a cubic scan then fails at the 2 000-unit pump instead
    # of running for minutes at 20 000.
    [lambda n: "x" + "`" * (3 * n), lambda n: "@" + "\\ " * n + "x"],
    ids=["backtick-run", "escaped-spaces"],
)
def test_a_memory_file_line_is_scanned_in_linear_time(tmp_path, build_pump):
    """The steering list reads every memory file on each request, so a line built to
    make a pattern backtrack must cost time in proportion to its length."""
    holder = tmp_path / "CLAUDE.md"

    def scan(text: str) -> None:
        holder.write_text(text, encoding="utf-8")
        assert len(list(plan._claude_imports([holder]))) <= 1

    assert_rejected_without_backtracking(scan, build_pump)


def test_a_link_to_a_switched_off_file_reads_switched_off_too(home, tmp_path):
    """A project tree link to a global file: the load sends their text once, so
    switching the global row off drops it for the project row as well."""
    from kiro_crew.context_assembly.agent_spec import steering_resource_documents

    always = (home / ".kiro" / "steering" / "always.md").resolve()
    project = tmp_path / "project"
    (project / ".kiro" / "steering").mkdir(parents=True)
    (project / ".kiro" / "steering" / "alias.md").symlink_to(always)
    rows = plan.chat_steering_plan(
        listed=list_steering_blocking(str(project))["files"],
        folder_documents=(),
        loader_documents=[
            (str(p), r, b is not None) for p, r, b in steering_resource_documents(str(project))
        ],
        provider_type=PROVIDER_CLAUDE_CODE,
        native_steering=False,
        project=str(project),
        agent=None,
        is_member=False,
        steering_off=frozenset({str(always)}),
    )
    by_name = {r["name"]: r for r in rows}
    assert (by_name["always.md"]["reason"], by_name["always.md"]["switch"]) == (
        plan.REASON_SWITCHED_OFF,
        plan.SWITCH_OFF,
    )
    assert (by_name["alias.md"]["reaches"], by_name["alias.md"]["reason"]) == (
        plan.REACHES_NO,
        plan.REASON_SWITCHED_OFF,
    )


@pytest.mark.parametrize("honours", [False, True])
def test_the_switch_follows_the_capability_not_the_label(home, monkeypatch, honours):
    """A codex chat is offered the switch only once its record says it honours it."""
    import dataclasses

    import kiro_crew.agent_sdk.capabilities as caps_mod

    real = caps_mod.capabilities_for

    def _codex(backend):
        record = real(backend)
        if backend == "codex":
            return dataclasses.replace(record, honors_chat_steering_off=honours)
        return record

    monkeypatch.setattr(caps_mod, "capabilities_for", _codex)
    listed = list_steering_blocking(None)["files"]
    entry = next(e for e in listed if e["name"] == "always.md")
    target = (home / ".kiro" / "steering" / "always.md").resolve()
    rows = plan.chat_steering_plan(
        listed=listed,
        folder_documents=(),
        provider_type="codex",
        native_steering=False,
        project=None,
        agent="kirocrew",
        is_member=False,
        loader_documents=[(entry["path"], target, True)],
    )
    row = next(r for r in rows if r["name"] == "always.md")
    assert row["switch"] == (plan.SWITCH_ON if honours else plan.SWITCH_NONE)


def test_a_document_past_the_load_budget_does_not_read_as_included(home):
    """The list reads the budget the turn's load applies: the 64-document cap
    leaves the last documents out, so their rows say they do not reach the chat."""
    for n in range(64):
        _write(home / ".kiro" / "steering" / f"d{n:03d}.md", f"R{n:03d}\n")
    rows = chat_steering._plan_blocking(_ChatSlot("main"), "main", None, (), "codex", False)
    reaches = {r["name"]: (r["reaches"], r["reason"]) for r in rows}
    # always.md and d000..d062 fill the 64 documents; d063 is past the budget.
    assert reaches["always.md"] == (plan.REACHES_YES, "")
    assert reaches["d062.md"] == (plan.REACHES_YES, "")
    assert reaches["d063.md"] == (plan.REACHES_NO, plan.REASON_NOT_LOADED)


def test_a_loader_document_past_the_budget_still_always_applies(home, tmp_path):
    """A budget omission changes whether a file is sent, not when it applies."""
    rules = _write(tmp_path / "rules.md", "# Rules\n").resolve()
    rows = plan.chat_steering_plan(
        listed=[],
        folder_documents=(),
        loader_documents=[("~/rules.md", rules, True)],
        loader_omitted=frozenset({rules}),
        provider_type="codex",
        native_steering=False,
        project=None,
        agent=None,
        is_member=False,
    )
    assert [(r["reaches"], r["reason"], r["applies"]) for r in rows] == [
        (plan.REACHES_NO, plan.REASON_NOT_LOADED, "always")
    ]
