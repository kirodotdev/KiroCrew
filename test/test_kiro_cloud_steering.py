"""Steering Kiro cloud syncs (the organization's and the user's) on the Steering tab.

KAS writes a replica of the account's CloudConfig under
``<kiro home>/cloud-cache/resolved/config`` and loads its steering itself. Crew
lists those documents read-only (``kiro_crew.dashboard.handlers.steering_cloud``),
serves no body, refuses every write, and keeps them out of the scan prompts and
the per-chat switch read. The chat side is pinned in ``test_chat_steering_off.py``.
"""

from __future__ import annotations

import json
import os
import time
from pathlib import Path
from unittest.mock import MagicMock

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from skill_browser_helpers import fake_home_fixture  # noqa: F401 -- requested by name

from kiro_crew import kiro_cloud_skills
from kiro_crew.dashboard.handlers import steering_cloud
from kiro_crew.dashboard.handlers.steering import (
    api_steering,
    api_steering_create,
    api_steering_detail,
    list_steering_blocking,
    steering_roots,
)
from kiro_crew.testing.links import make_dir_link

_OWNER = "U0OWNER0000"
ORG_RULE = "ORG-CLOUD-STEERING-RULE-5c2a"


@pytest.fixture
def home(fake_home, monkeypatch):
    monkeypatch.delenv("KIRO_HOME", raising=False)
    return fake_home


def _replica(home: Path, *, layers=("organization",)) -> Path:
    root = home / ".kiro" / "cloud-cache" / "resolved" / "config"
    root.mkdir(parents=True, exist_ok=True)
    listed = [{"scope": layer, "assertions": {}} for layer in layers]
    (root / "state.json").write_text(
        json.dumps({"syncedAt": 1, "files": {}, "layers": listed}), encoding="utf-8"
    )
    return root


def _doc(root: Path, layer: str, rel: str, body: str = "# Title\nrules\n") -> Path:
    path = root / layer / "steering" / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(body, encoding="utf-8", newline="")
    return path


def _both_layers(home: Path) -> tuple[Path, Path, Path]:
    """A replica with one organization document and one of the user's own."""
    root = _replica(home)
    org = _doc(root, "organization", "org-rules.md", f"# Org rules\n{ORG_RULE}\n")
    mine = _doc(root, "user", "mine.md", "---\ninclusion: manual\n---\n# Mine\n")
    return root, org, mine


def _cloud_keys() -> list[str]:
    rows, _ = steering_cloud.list_cloud_steering_blocking(500)
    return [row["key"] for row in rows]


async def _call(method: str, path: str, body: object = None) -> tuple[int, dict]:
    """Call the Steering tab's API as the dashboard owner, with no project set."""

    @web.middleware
    async def owner(request, handler):
        request["user"] = _OWNER
        request["app"] = ""
        return await handler(request)

    slot = MagicMock(project="", is_restricted=False)
    app = web.Application(middlewares=[owner])
    app["state"] = MagicMock(_slots={"default": slot}, _restricted_keys=set(), owner_id=_OWNER)
    app.router.add_get("/api/steering", api_steering)
    app.router.add_post("/api/steering", api_steering_create)
    app.router.add_route("*", "/api/steering/{key:.+}", api_steering_detail)
    async with TestClient(TestServer(app)) as client:
        resp = await client.request(method, path, json=body)
        return resp.status, await resp.json()


async def _listed() -> dict[str, dict]:
    status, data = await _call("GET", "/api/steering")
    assert status == 200
    assert data["cloud_truncated"] is False
    return {row["key"]: row for row in data["files"]}


# ── What the tab lists ──


@pytest.mark.asyncio
async def test_both_layers_list_read_only_beside_the_users_own_files(home):
    _root, org, mine = _both_layers(home)
    (home / ".kiro" / "steering").mkdir(parents=True)
    (home / ".kiro" / "steering" / "local.md").write_text("# Local\n", encoding="utf-8")

    rows = await _listed()

    assert list(rows) == ["user/local.md", "kiro-org/org-rules.md", "kiro-cloud/mine.md"]
    assert rows["kiro-org/org-rules.md"] == {
        "key": "kiro-org/org-rules.md",
        "name": "org-rules.md",
        "rel": "org-rules.md",
        "source": "kiro-org",
        "path": "~" + str(org)[len(str(home)) :],
        "size": org.stat().st_size,
        "description": "Org rules",
        "inclusion": "always",
        "inclusion_declared": "",
        "file_match_pattern": "",
        "linked": False,
        "editable": False,
        "readable": False,
        "target": "",
    }
    cloud = rows["kiro-cloud/mine.md"]
    assert (cloud["source"], cloud["description"], cloud["inclusion"]) == (
        "kiro-cloud",
        "Mine",
        "manual",
    )
    assert (cloud["editable"], cloud["readable"]) == (False, False)
    assert rows["user/local.md"]["editable"] is True
    assert mine.read_text(encoding="utf-8").endswith("# Mine\n")


@pytest.mark.asyncio
async def test_an_empty_replica_lists_no_cloud_steering(home):
    root = _replica(home, layers=("organization", "user"))
    (root / "organization" / "steering").mkdir(parents=True)
    (root / "user" / "skills" / "a-skill").mkdir(parents=True)
    (root / "user" / "skills" / "a-skill" / "SKILL.md").write_text("---\nname: a-skill\n---\n")

    assert await _listed() == {}

    _doc(root, "user", "mine.md")
    assert list(await _listed()) == ["kiro-cloud/mine.md"]


@pytest.mark.asyncio
async def test_a_replica_mid_sync_lists_no_cloud_steering(home):
    root, _org, _mine = _both_layers(home)
    lock = root / ".sync.lock.lock"
    lock.mkdir()

    assert kiro_cloud_skills.replica_steering_roots() == []
    assert await _listed() == {}

    lock.rmdir()
    assert list(await _listed()) == ["kiro-org/org-rules.md", "kiro-cloud/mine.md"]


def test_the_org_layer_lists_only_while_the_state_names_it(home):
    root = _replica(home, layers=())
    _doc(root, "organization", "org-rules.md")
    _doc(root, "user", "mine.md")

    assert _cloud_keys() == ["kiro-cloud/mine.md"]

    _replica(home, layers=("organization",))
    assert _cloud_keys() == ["kiro-org/org-rules.md", "kiro-cloud/mine.md"]


# ── Nothing but listing ──


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("method", "path", "body"),
    [
        ("POST", "/api/steering", {"name": "new.md", "content": "# New\n", "source": "kiro-org"}),
        ("POST", "/api/steering", {"name": "new.md", "content": "# New\n", "source": "kiro-cloud"}),
        ("PUT", "/api/steering/kiro-org/org-rules.md", {"content": "# Changed\n"}),
        ("PUT", "/api/steering/kiro-cloud/mine.md", {"content": "# Changed\n"}),
        ("DELETE", "/api/steering/kiro-org/org-rules.md", None),
        ("DELETE", "/api/steering/kiro-cloud/mine.md", None),
    ],
    ids=["create-org", "create-cloud", "update-org", "update-cloud", "delete-org", "delete-cloud"],
)
async def test_every_write_route_refuses_a_cloud_document(home, method, path, body):
    root, org, mine = _both_layers(home)
    before = {p: p.read_bytes() for p in (org, mine)}
    assert set(await _listed()) == {"kiro-org/org-rules.md", "kiro-cloud/mine.md"}

    status, data = await _call(method, path, body)

    expected = (400, "invalid_source") if method == "POST" else (404, "steering_not_found")
    assert (status, data["code"]) == expected
    assert {p: p.read_bytes() for p in (org, mine)} == before
    assert sorted(p.name for p in root.rglob("*.md")) == ["mine.md", "org-rules.md"]
    assert not (home / ".kiro" / "steering").exists()


@pytest.mark.asyncio
async def test_no_route_serves_a_cloud_documents_body(home):
    _both_layers(home)
    assert "kiro-org/org-rules.md" in await _listed()

    status, data = await _call("GET", "/api/steering/kiro-org/org-rules.md")

    assert (status, data["code"]) == (404, "steering_not_found")
    assert ORG_RULE not in json.dumps(data)


def test_the_scan_prompts_and_the_chat_switch_read_holds_no_cloud_document(home):
    """``list_steering_blocking`` feeds the per-chat steering list, and
    ``steering_roots`` names the folders it scans; neither knows the replica."""
    root, _org, _mine = _both_layers(home)
    assert _cloud_keys() == ["kiro-org/org-rules.md", "kiro-cloud/mine.md"]

    assert list_steering_blocking(None)["files"] == []
    assert not any(root in path.parents for _source, path in steering_roots(None))


# ── Nearby inputs ──


def test_a_stale_sync_lock_does_not_hide_the_documents(home):
    root, _org, _mine = _both_layers(home)
    lock = root / ".sync.lock.lock"
    lock.mkdir()
    old = time.time() - 60
    os.utime(lock, (old, old))

    assert _cloud_keys() == ["kiro-org/org-rules.md", "kiro-cloud/mine.md"]


@pytest.mark.parametrize("case", ["not json", "not an object", "missing", "a directory"])
def test_an_unreadable_state_lists_no_cloud_steering(home, case):
    root, _org, _mine = _both_layers(home)
    assert _cloud_keys() == ["kiro-org/org-rules.md", "kiro-cloud/mine.md"]
    state = root / "state.json"
    if case == "not json":
        state.write_text('{"layers": [', encoding="utf-8")
    elif case == "not an object":
        state.write_text("[]", encoding="utf-8")
    else:
        state.unlink()
        if case == "a directory":
            state.mkdir()

    assert _cloud_keys() == []


def test_only_plain_markdown_documents_are_listed(home):
    root = _replica(home)
    _doc(root, "user", "team/style.md")
    _doc(root, "user", "notes.txt")
    _doc(root, "user", "settings.json", "{}")
    _doc(root, "user", ".hidden.md")
    (root / "user" / "steering" / "folder.md").mkdir()

    assert _cloud_keys() == ["kiro-cloud/team/style.md"]


def test_a_link_in_the_replica_is_never_listed(home, tmp_path):
    root = _replica(home)
    kept = _doc(root, "user", "kept.md")
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "secret.md").write_text("# SECRET-HEADING\n", encoding="utf-8")
    steering = root / "user" / "steering"
    (steering / "out.md").symlink_to(outside / "secret.md")
    (steering / "in.md").symlink_to(kept)
    make_dir_link(steering / "sub", outside)

    rows, _ = steering_cloud.list_cloud_steering_blocking(500)

    assert [row["key"] for row in rows] == ["kiro-cloud/kept.md"]
    assert "SECRET-HEADING" not in json.dumps(rows)


@pytest.mark.parametrize("linked", ["organization", "organization/steering"])
def test_a_layer_linked_out_of_the_replica_lists_nothing(home, tmp_path, linked):
    root = _replica(home)
    _doc(root, "user", "mine.md")
    outside = tmp_path / "outside"
    target = outside / "steering" if linked == "organization" else outside
    target.mkdir(parents=True)
    (target / "secret.md").write_text("# SECRET-HEADING\n", encoding="utf-8")
    (root / linked).parent.mkdir(parents=True, exist_ok=True)
    make_dir_link(root / linked, outside)

    rows, _ = steering_cloud.list_cloud_steering_blocking(500)

    assert [row["key"] for row in rows] == ["kiro-cloud/mine.md"]
    assert "SECRET-HEADING" not in json.dumps(rows)


def test_a_layer_linked_to_the_other_layer_is_not_listed_under_its_name(home):
    root = _replica(home)
    _doc(root, "user", "mine.md")
    (root / "organization").mkdir()
    make_dir_link(root / "organization" / "steering", root / "user" / "steering")

    assert _cloud_keys() == ["kiro-cloud/mine.md"]


def test_a_hardlinked_file_is_not_listed(home, tmp_path):
    root = _replica(home)
    _doc(root, "user", "kept.md")
    secret = tmp_path / "secret.txt"
    secret.write_text("# SECRET-HEADING\n" + "x" * 4000, encoding="utf-8")
    os.link(secret, root / "user" / "steering" / "alias.md")

    assert _cloud_keys() == ["kiro-cloud/kept.md"]


def test_the_listing_stops_at_the_room_it_is_given(home):
    root, _org, _mine = _both_layers(home)
    _doc(root, "user", "more.md")

    rows, cut = steering_cloud.list_cloud_steering_blocking(2)
    assert [row["key"] for row in rows] == ["kiro-org/org-rules.md", "kiro-cloud/mine.md"]
    assert cut is True
    assert steering_cloud.list_cloud_steering_blocking(0) == ([], True)
    for room in (3, 4):
        rows, cut = steering_cloud.list_cloud_steering_blocking(room)
        assert len(rows) == 3
        assert cut is False


def test_a_walk_budget_marks_the_listing_incomplete(home, monkeypatch):
    root, _org, _mine = _both_layers(home)
    _doc(root, "organization", "other.md")
    monkeypatch.setattr("kiro_crew.dashboard.handlers.steering.STEERING_MAX_WALK_ENTRIES", 1)

    rows, cut = steering_cloud.list_cloud_steering_blocking(10)

    assert len(rows) == 2
    assert cut is True


@pytest.mark.asyncio
async def test_a_full_local_listing_does_not_hide_the_cloud_documents(home, monkeypatch):
    import kiro_crew.dashboard.handlers.steering as steering_mod

    monkeypatch.setattr(steering_mod, "STEERING_MAX_FILES", 2)
    root, _org, _mine = _both_layers(home)
    _doc(root, "user", "more.md")
    local = home / ".kiro" / "steering"
    local.mkdir(parents=True)
    for name in ("a.md", "b.md", "c.md"):
        (local / name).write_text("# Local\n", encoding="utf-8")

    status, data = await _call("GET", "/api/steering")
    assert status == 200
    assert data["cloud_truncated"] is True
    assert [row["key"] for row in data["files"]] == [
        "user/a.md",
        "user/b.md",
        "kiro-org/org-rules.md",
        "kiro-cloud/mine.md",
    ]
