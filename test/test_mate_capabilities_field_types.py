# SPDX-License-Identifier: Apache-2.0
"""The shared capabilities save keeps a Bot's file as written when it cannot read it.

A field of the wrong type is refused with 409 ``invalid_spec`` naming that field,
so a save of another server never rewrites the owner's text. A save whose file
would be too large for the reader to open again is refused with 413
``spec_too_large`` before anything is written. A write that fails leaves the
revoked-approvals record as it was before the save.
"""

from __future__ import annotations

import json

import pytest
from agent_capabilities_helpers import _accepting_kiro_cli  # noqa: F401
from agent_capabilities_helpers import capability_app_fixture  # noqa: F401
from agent_capabilities_helpers import editor_fixture  # noqa: F401

from conftest import make_dir_link
from kiro_crew import agent_capabilities_fields, hooks, mate_approval_revocations, mate_capabilities
from kiro_crew.agent_capabilities import CapabilityError
from kiro_crew.config import paths

OTHER = {"section": "mcpServers", "id": "other", "action": "set", "value": {"command": "o"}}


@pytest.fixture
def bot(tmp_path, monkeypatch):
    mates = tmp_path / "mates" / "agents"
    mates.mkdir(parents=True)
    monkeypatch.setattr(paths, "mate_agents_dir", lambda: mates)
    monkeypatch.setattr(mate_capabilities, "mate_agents_dir", lambda: mates)
    monkeypatch.setattr(mate_capabilities, "worker_summary", lambda member, catalog: None)
    path = mates / "pixel.json"

    def write(spec: dict) -> bytes:
        path.write_text(json.dumps(spec), encoding="utf-8")
        return path.read_bytes()

    return path, write


def _save(spec: dict, *operations: dict) -> dict:
    body = {
        "revision": mate_capabilities._revision(spec),
        "operations": list(operations),
        "accept_parent": [],
        "accept_members": [],
    }
    preview = mate_capabilities.preview("pixel", body, {})
    return mate_capabilities.put("pixel", {**body, "preview_token": preview["preview_token"]}, {})


def _refusal(spec: dict) -> CapabilityError:
    with pytest.raises(CapabilityError) as caught:
        _save(spec, OTHER)
    return caught.value


@pytest.mark.parametrize("value", ["read", "*", {"read": True}, 5, True, None, ["read", 1]])
def test_an_auto_approve_that_is_not_a_list_of_names_is_refused_and_kept(bot, value):
    path, write = bot
    spec = {"name": "pixel", "mcpServers": {"tickets": {"command": "t", "autoApprove": value}}}
    before = write(spec)

    exc = _refusal(spec)

    assert (exc.code, exc.status) == ("invalid_spec", 409)
    assert exc.detail == "mcpServers.tickets.autoApprove"
    assert path.read_bytes() == before
    with pytest.raises(CapabilityError) as read:
        mate_capabilities.get("pixel", {})
    assert read.value.detail == "mcpServers.tickets.autoApprove"


@pytest.mark.parametrize(
    "spec,field",
    [
        ({"mcpServers": ["tickets"]}, "mcpServers"),
        ({"mcpServers": {"tickets": "t"}}, "mcpServers.tickets"),
        ({"mcpServers": {"tickets": {"command": "t", "env": {"K": 1}}}}, "mcpServers.tickets.env"),
        ({"mcpServers": {"tickets": {"command": "t", "args": "a"}}}, "mcpServers.tickets.args"),
        ({"mcpServers": {"tickets": {"url": ""}}}, "mcpServers.tickets.url"),
        ({"mcpServers": {}, "tools": "read"}, "tools"),
        ({"mcpServers": {}, "allowedTools": [1]}, "allowedTools"),
        ({"mcpServers": {}, "resources": "file://a"}, "resources"),
        ({"mcpServers": {}, "prompt": 5}, "prompt"),
        ({"mcpServers": {}, "model": ["m"]}, "model"),
    ],
)
def test_each_field_of_the_wrong_type_is_named_and_kept(bot, spec, field):
    path, write = bot
    spec = {"name": "pixel", **spec}
    before = write(spec)

    exc = _refusal(spec)

    assert (exc.code, exc.detail) == ("invalid_spec", field)
    assert path.read_bytes() == before


def test_a_list_of_names_still_saves(bot):
    path, write = bot
    spec = {"name": "pixel", "mcpServers": {"tickets": {"command": "t", "autoApprove": ["read"]}}}
    write(spec)

    _save(spec, OTHER)

    saved = json.loads(path.read_text())["mcpServers"]
    assert saved["tickets"]["autoApprove"] == ["read"] and saved["other"] == {"command": "o"}


@pytest.mark.parametrize("value", ["hand", {"a": 1}, 5])
def test_a_skills_value_the_rows_do_not_read_is_written_back_as_it_was(bot, value):
    # The rows read skills from ``resources``. A top-level ``skills`` that is not
    # a list is copied through untouched, so a save loses none of it.
    path, write = bot
    spec = {"name": "pixel", "mcpServers": {}, "skills": value}
    write(spec)

    _save(spec, OTHER)

    assert json.loads(path.read_text())["skills"] == value


def _sized(path, write, monkeypatch, extra: int) -> tuple[dict, bytes]:
    spec = {"name": "pixel", "mcpServers": {"big": {"command": "b", "args": ["x" * 2000]}}}
    before = write(spec)
    after = {**spec, "mcpServers": {**spec["mcpServers"], "other": {"command": "o"}}}
    length = len(agent_capabilities_fields.file_bytes(after))
    monkeypatch.setattr(hooks, "MAX_FILE_BYTES", length - extra)
    return spec, before


def test_a_save_past_the_read_limit_is_refused_and_writes_nothing(bot, monkeypatch, tmp_path):
    path, write = bot
    spec, before = _sized(path, write, monkeypatch, 1)
    record = mate_approval_revocations._path()

    exc = _refusal(spec)

    assert (exc.code, exc.status, exc.detail) == ("spec_too_large", 413, "mcpServers.big")
    assert path.read_bytes() == before
    assert not record.exists()


def test_a_save_that_ends_at_the_read_limit_is_written_and_read_back(bot, monkeypatch):
    path, write = bot
    spec, _ = _sized(path, write, monkeypatch, 0)

    _save(spec, OTHER)

    assert "other" in json.loads(path.read_text())["mcpServers"]
    assert any(r["id"] == "other" for r in mate_capabilities.get("pixel", {})["rows"])


def test_switching_off_a_base_approval_keeps_a_hand_edit_made_meanwhile(bot, monkeypatch):
    # A base approval lives in the record, so this save has nothing to write to the file.
    path, write = bot
    spec = {"name": "pixel", "prompt": "old", "mcpServers": {}}
    write(spec)
    by_hand = {**spec, "prompt": "typed by hand"}
    toggles = mate_capabilities._base_toggles

    def edited_after_the_read(member, body):
        if "preview_token" in body:
            write(by_hand)
        return toggles(member, body)

    monkeypatch.setattr(
        mate_capabilities,
        "_base_approvals",
        lambda: {"allowedTools": {"@base/read"}, "autoApprove": set()},
    )
    monkeypatch.setattr(mate_capabilities, "_base_toggles", edited_after_the_read)

    _save(spec, {"section": "allowedTools", "id": "@base/read", "action": "remove"})

    assert json.loads(path.read_text(encoding="utf-8")) == by_hand
    assert "@base/read" in mate_approval_revocations.revoked("pixel")


def test_a_save_writes_the_bots_id_as_the_files_name(bot):
    # Pinned on purpose: the file is the Bot's own, and ``name`` always says which Bot.
    path, write = bot
    spec = {"name": "typed by hand", "mcpServers": {}}
    write(spec)

    _save(spec, OTHER)

    assert json.loads(path.read_text(encoding="utf-8"))["name"] == "pixel"


def test_a_write_that_fails_leaves_the_revocations_as_they_were(bot, monkeypatch):
    path, write = bot
    spec = {
        "name": "pixel",
        "mcpServers": {"t": {"command": "t", "autoApprove": ["read", "edit"]}},
    }
    before = write(spec)
    mate_approval_revocations.record("pixel", ["@t/old"], [])
    record = mate_approval_revocations._path().read_bytes()

    def fail(*args, **kwargs):
        raise OSError("disk full")

    monkeypatch.setattr(mate_capabilities, "atomic_write", fail)
    with pytest.raises(OSError):
        _save(spec, {"section": "autoApprove", "id": "@t/read", "action": "remove"})

    assert path.read_bytes() == before
    assert mate_approval_revocations._path().read_bytes() == record


@pytest.mark.asyncio
async def test_the_page_answer_names_the_field(editor, capability_app):
    from aiohttp.test_utils import TestClient, TestServer

    _, _, specs, parent = editor
    app, _ = capability_app
    bad = {**parent, "mcpServers": {"search": {"command": "search", "autoApprove": "*"}}}
    (specs / "parent.json").write_text(json.dumps(bad), encoding="utf-8")
    async with TestClient(TestServer(app)) as client:
        response = await client.get("/api/agents/A/capabilities")
        assert response.status == 409
        assert await response.json() == {
            "error": "invalid_spec",
            "code": "invalid_spec",
            "detail": "mcpServers.search.autoApprove",
        }


@pytest.mark.asyncio
async def test_the_page_looks_up_the_file_off_the_event_loop(editor, capability_app, monkeypatch):
    import threading

    from aiohttp.test_utils import TestClient, TestServer

    from kiro_crew import agent_capabilities_fields

    _, _, specs, parent = editor
    app, _ = capability_app
    bad = {**parent, "mcpServers": {"search": {"command": "search", "autoApprove": "*"}}}
    (specs / "parent.json").write_text(json.dumps(bad), encoding="utf-8")
    seen: list[threading.Thread] = []

    def where(_name: str) -> str:
        seen.append(threading.current_thread())
        return "A.json"

    monkeypatch.setattr(agent_capabilities_fields, "shown_file", where)
    async with TestClient(TestServer(app)) as client:
        response = await client.get("/api/agents/A/capabilities")
        assert (response.status, (await response.json())["file"]) == (409, "A.json")
    assert seen and threading.current_thread() not in seen


@pytest.mark.parametrize(
    ("is_bot", "under_home", "shown"),
    [
        (True, True, "~/.kiro/mates/agents/pixel.json"),
        (True, False, "pixel.json"),
        (False, True, ""),
    ],
)
def test_a_refusal_says_where_a_bots_file_is(monkeypatch, tmp_path, is_bot, under_home, shown):
    from pathlib import Path

    from kiro_crew import agent_capabilities_fields, mate_capabilities, mate_config

    home = tmp_path / "home"
    root = home if under_home else tmp_path / "elsewhere"
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: home))
    monkeypatch.setattr(mate_capabilities, "binding_is_mate", lambda _m: is_bot)
    monkeypatch.setattr(
        mate_config, "mate_config_path", lambda m: root / ".kiro" / "mates" / "agents" / f"{m}.json"
    )
    where = agent_capabilities_fields.shown_file("pixel")
    assert where == shown
    assert str(tmp_path) not in where


def test_a_refusal_never_names_the_home_folder(monkeypatch, tmp_path):
    from pathlib import Path

    from kiro_crew import agent_capabilities_fields, mate_capabilities, mate_config

    home = tmp_path / "home" / "someone"
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: home))
    monkeypatch.setattr(mate_capabilities, "binding_is_mate", lambda _m: True)
    for path in (home / "a" / "pixel.json", tmp_path / "home" / "other" / "pixel.json"):
        monkeypatch.setattr(mate_config, "mate_config_path", lambda _m, p=path: p)
        where = agent_capabilities_fields.shown_file("pixel")
        assert where.startswith("~/") or "/" not in where
        assert "someone" not in where and "other" not in where


def test_a_home_reached_through_a_link_still_reads_as_home(monkeypatch, tmp_path):
    """``KIRO_HOME`` is read resolved, so the file is under the home's real folder."""
    from pathlib import Path

    from kiro_crew import agent_capabilities_fields, mate_capabilities, mate_config

    real = tmp_path / "local" / "someone"
    real.mkdir(parents=True)
    link = tmp_path / "someone"
    make_dir_link(link, real)
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: link))
    monkeypatch.setattr(mate_capabilities, "binding_is_mate", lambda _m: True)
    path = real.resolve() / ".kiro" / "mates" / "agents" / "pixel.json"
    monkeypatch.setattr(mate_config, "mate_config_path", lambda _m: path)
    assert agent_capabilities_fields.shown_file("pixel") == "~/.kiro/mates/agents/pixel.json"


def _crlf(content: str) -> bytes:
    # What text mode writes on Windows: every newline as two bytes.
    return content.replace("\n", "\r\n").encode("utf-8")


@pytest.mark.parametrize("extra,refused", [(0, False), (1, True)])
def test_the_limit_counts_the_bytes_written_where_a_newline_is_two(
    bot, monkeypatch, extra, refused
):
    from kiro_crew import atomic_write

    path, write = bot
    spec = {"name": "pixel", "mcpServers": {"big": {"command": "b", "args": ["x" * 2000]}}}
    before = write(spec)
    after = {**spec, "mcpServers": {**spec["mcpServers"], "other": {"command": "o"}}}
    written = _crlf(json.dumps(after, indent=2) + "\n")
    monkeypatch.setattr(atomic_write, "text_bytes", _crlf)
    monkeypatch.setattr(hooks, "MAX_FILE_BYTES", len(written) - extra)

    if refused:
        assert _refusal(spec).code == "spec_too_large"
        assert path.read_bytes() == before
    else:
        _save(spec, OTHER)
        assert path.read_bytes() == written


@pytest.fixture
def kit(bot, tmp_path, monkeypatch):
    from kiro_crew import mate_worker_kit

    user = tmp_path / "agents"
    user.mkdir()
    template = {"name": "release-bot", "mcpServers": {"jira": {"command": "jira-mcp"}}}
    (user / "release-bot.json").write_text(json.dumps(template), encoding="utf-8")
    monkeypatch.setattr(paths, "kiro_agents_dir", lambda: user)
    monkeypatch.setattr(mate_capabilities, "binding_is_mate", lambda member: member == "pixel")
    return mate_worker_kit


@pytest.mark.parametrize("step", ["preview", "apply"])
def test_adding_abilities_refuses_an_auto_approve_it_would_drop(bot, kit, step):
    path, write = bot
    spec = {"name": "pixel", "mcpServers": {"tickets": {"command": "t", "autoApprove": "read"}}}
    before = write(spec)
    body = {"template": "release-bot", "revision": "any"}

    with pytest.raises(kit.WorkerKitError) as caught:
        getattr(kit, step)("pixel", body)

    assert (caught.value.code, caught.value.status) == ("invalid_spec", 409)
    assert caught.value.detail == "mcpServers.tickets.autoApprove"
    assert path.read_bytes() == before


@pytest.mark.parametrize("step", ["preview", "apply"])
def test_adding_an_agent_whose_server_the_page_cannot_read_writes_nothing(bot, kit, tmp_path, step):
    path, write = bot
    before = write({"name": "pixel", "mcpServers": {}})
    template = {"name": "release-bot", "mcpServers": {"jira": {"command": "j", "env": {"P": 1}}}}
    (tmp_path / "agents" / "release-bot.json").write_text(json.dumps(template), encoding="utf-8")

    with pytest.raises(kit.WorkerKitError) as caught:
        getattr(kit, step)("pixel", {"template": "release-bot", "revision": "any"})

    assert (caught.value.code, caught.value.detail) == (
        "template_unreadable",
        "mcpServers.jira.env",
    )
    assert path.read_bytes() == before


def _add_template(tmp_path, **fields):
    template = {"name": "release-bot", "mcpServers": {"jira": {"command": "j"}}, **fields}
    (tmp_path / "agents" / "release-bot.json").write_text(json.dumps(template), encoding="utf-8")


@pytest.mark.parametrize(
    "template,expected",
    [
        ({}, ["release", {"name": "custom"}]),
        ({"skills": ["triage"]}, ["release", {"name": "custom"}, "triage"]),
    ],
)
def test_adding_an_agent_keeps_every_skills_entry(bot, kit, tmp_path, template, expected):
    path, write = bot
    write({"name": "pixel", "skills": ["release", {"name": "custom"}]})
    _add_template(tmp_path, **template)

    revision = kit.preview("pixel", {"template": "release-bot"})["revision"]
    kit.apply("pixel", {"template": "release-bot", "revision": revision})

    assert json.loads(path.read_text(encoding="utf-8"))["skills"] == expected


@pytest.mark.parametrize("step", ["preview", "apply"])
@pytest.mark.parametrize("held", ["release", None, {"a": "b"}])
@pytest.mark.parametrize("key", ["skills", "excludedTools"])
def test_an_add_into_a_field_that_is_not_a_list_refuses_it(bot, kit, tmp_path, step, held, key):
    path, write = bot
    before = write({"name": "pixel", key: held})
    _add_template(tmp_path, **{key: ["@jira/delete_issue"]})

    with pytest.raises(kit.WorkerKitError) as caught:
        getattr(kit, step)("pixel", {"template": "release-bot", "revision": "any"})

    assert (caught.value.code, caught.value.detail) == ("invalid_spec", key)
    assert path.read_bytes() == before


def test_adding_an_agent_keeps_every_excluded_tools_entry(bot, kit, tmp_path):
    path, write = bot
    write({"name": "pixel", "excludedTools": ["shell", {"name": "custom"}]})
    _add_template(tmp_path, excludedTools=["@jira/delete_issue"])

    revision = kit.preview("pixel", {"template": "release-bot"})["revision"]
    kit.apply("pixel", {"template": "release-bot", "revision": revision})

    after = json.loads(path.read_text(encoding="utf-8"))["excludedTools"]
    assert after == ["shell", {"name": "custom"}, "@jira/delete_issue"]


def test_the_kit_view_still_reads_a_file_the_page_refuses(bot, kit):
    # The view (and the event reader, through the same read) keeps working on a
    # file with one bad field; only an add or a save is refused.
    _, write = bot
    write({"name": "pixel", "mcpServers": {"tickets": {"command": "t", "autoApprove": "read"}}})

    assert kit.view("pixel")["member"] == "pixel"


def test_a_parent_templates_bad_field_is_not_blamed_on_the_bots_file():
    # A follower's parent template is another file, so its refusal names no
    # field the follower's sentence would place in "this bot's file".
    from kiro_crew import agent_capabilities

    parent = {"mcpServers": {"search": {"command": "s", "autoApprove": "*"}}}
    intent = {"accepted": {s: {} for s in agent_capabilities.SECTIONS}, "overrides": {}}

    with pytest.raises(CapabilityError) as caught:
        agent_capabilities.resolve_effective({}, parent, intent, {})

    assert (caught.value.code, getattr(caught.value, "detail", "")) == ("invalid_spec", "")


def test_a_grant_is_not_written_while_the_revocations_cannot_be_read(bot):
    path, write = bot
    spec = {"name": "pixel", "mcpServers": {"t": {"command": "t"}}}
    before = write(spec)
    mate_approval_revocations._path().write_text("{", encoding="utf-8")

    with pytest.raises(mate_approval_revocations.RevocationsUnreadable):
        _save(spec, {"section": "autoApprove", "id": "@t/read", "action": "set", "value": True})

    assert path.read_bytes() == before
