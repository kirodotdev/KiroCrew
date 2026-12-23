"""Skills an app writes for the person (``permissions.skills: "own"``).

Pinned here: an app's own token with the grant creates, updates (compare-and-swap on
``base_hash``), turns off and deletes text-only skills under ``<skills>/<app>/user/``;
a new or changed body is held in the owner's pending queue and enters no catalog until
the owner approves it, while the approved body stays live; a dismissal
keeps the live body and shows the app ``dismissed``. Every other caller gets 404, an
app without the grant 403 ``skills_permission_required``. An app never reaches another
app's namespace, a link planted in the namespace is refused, and an uninstall backs the
folder up. The manifest permission parses only ``"own"``, is held on an update that
adds it, and is named at install.
"""

from __future__ import annotations

import json
import os
import stat
from collections.abc import AsyncIterator
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
import pytest_asyncio
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from kiro_crew.apps import app_owned_skills as store_mod
from kiro_crew.apps import app_owned_skills_routes as routes_mod
from kiro_crew.apps.manifest import CORE_APP_ROUTE_SEGMENTS, AppManifest
from kiro_crew.apps.manifest_sections import Permissions
from kiro_crew.dashboard.handlers import prompts as H
from kiro_crew.skills import PendingApprovalRefused, SkillsLoader
from kiro_crew.testing.links import make_dir_link

APP = "quartizo"
OTHER = "other-app"


def _body(slug: str, text: str = "Do the weekly review.", **extra: str) -> str:
    lines = [f"name: {slug}", "description: a weekly review"]
    lines += [f"{k}: {v}" for k, v in extra.items()]
    return "---\n" + "\n".join(lines) + "\n---\n" + text + "\n"


@pytest.fixture()
def loader(tmp_path: Path) -> SkillsLoader:
    return SkillsLoader(skills_path=tmp_path / "skills", install_builtins=False)


@pytest.fixture(autouse=True)
def installed(_floor_monkeypatch: pytest.MonkeyPatch) -> set[str]:
    apps = {APP, OTHER}
    _floor_monkeypatch.setattr(store_mod, "_is_installed", lambda name: name in apps)
    return apps


def _catalog(loader: SkillsLoader) -> dict[str, str]:
    store_mod.invalidate_catalogs(loader._dir)
    return {s["key"]: Path(s["path"]).read_text("utf-8") for s in loader.list_skills()}


def _approve(loader: SkillsLoader, app: str, slug: str) -> str:
    store = store_mod.AppSkillStore(loader, app)
    detail = store.pending_detail(slug)
    assert detail is not None
    return store.approve(slug, detail["content_sha256"])


# --- the content an app may write ---------------------------------------------------


@pytest.mark.parametrize(
    ("content", "code"),
    [
        ("", "content_required"),
        (123, "content_required"),
        ("just a body\n", "frontmatter_required"),
        ("---\nname: weekly\n---\nbody\n", "description_required"),
        ("---\nname: other\ndescription: d\n---\nbody\n", "skill_name_mismatch"),
        (
            "---\nname: weekly\ndescription: d\nalways: true\n---\nb\n",
            "unsupported_frontmatter_key",
        ),
        ("x" * (store_mod.MAX_CONTENT_BYTES + 1), "content_too_large"),
    ],
    ids=["empty", "not-text", "no-frontmatter", "no-description", "name", "always", "size"],
)
def test_content_outside_the_contract_is_refused(content: Any, code: str) -> None:
    with pytest.raises(store_mod.AppSkillError) as err:
        store_mod.validate_content("weekly", content)
    assert err.value.code == code


def test_content_holding_a_credential_is_refused() -> None:
    from kiro_crew.testing.synthetic_credentials import github_classic  # noqa: PLC0415

    with pytest.raises(store_mod.AppSkillError) as err:
        store_mod.validate_content("weekly", _body("weekly", f"token {github_classic()}"))
    assert err.value.code == "skill_content_has_credentials"


@pytest.mark.parametrize(
    "slug",
    ["", "A", "-x", "x-", "a/b", "..", "a" * 65, "a_b", "user~x", "con", "com1"]
    + ["site-packages"],
)
def test_a_slug_outside_the_pattern_is_refused(slug: str) -> None:
    with pytest.raises(store_mod.AppSkillError) as err:
        store_mod.validate_slug(slug)
    assert err.value.code == "invalid_slug"


def test_pending_ids_round_trip_and_reject_junk() -> None:
    pid = store_mod.pending_id(APP, "weekly")
    assert store_mod.is_pending_id(pid)
    assert store_mod.parse_pending_id(pid) == (APP, "weekly")
    for junk in ("app~", "app~quartizo", "app~Bad~x", "app~quartizo~../x", "weekly"):
        assert store_mod.parse_pending_id(junk) is None


# --- the store: nothing reaches the catalog before approval -------------------------


def test_a_create_is_pending_and_outside_the_catalog_until_approved(loader: SkillsLoader) -> None:
    store = store_mod.AppSkillStore(loader, APP)
    entry = store.create("weekly", _body("weekly"))
    assert entry["status"] == store_mod.STATUS_PENDING
    assert entry["live"] is False and entry["liveHash"] is None
    assert entry["hash"] == store_mod.content_hash(_body("weekly"))
    assert f"{APP}/user/weekly" not in _catalog(loader)

    assert _approve(loader, APP, "weekly") == f"{APP}/user/weekly"
    assert _catalog(loader)[f"{APP}/user/weekly"] == _body("weekly")
    entry = store.entry("weekly")
    assert entry is not None and entry["status"] == store_mod.STATUS_LIVE
    assert entry["liveHash"] == entry["hash"]


def test_a_live_skill_reports_when_its_body_last_changed(loader: SkillsLoader) -> None:
    """With nothing waiting, ``updatedAt`` is the live body's file time, on or off."""
    store = store_mod.AppSkillStore(loader, APP)
    store.create("weekly", _body("weekly"))
    _approve(loader, APP, "weekly")
    stamp = 1_796_000_000
    os.utime(store.ns / "weekly" / "SKILL.md", (stamp, stamp))
    entry = store.entry("weekly")
    assert entry is not None and entry["updatedAt"] == "2026-11-30T00:53:20+00:00"

    store.set_enabled("weekly", False)
    os.utime(store.ns / ".disabled" / "weekly" / "SKILL.md", (stamp + 60, stamp + 60))
    entry = store.entry("weekly")
    assert entry is not None and entry["updatedAt"] == "2026-11-30T00:54:20+00:00"


def test_an_update_leaves_the_approved_body_live_until_approved(loader: SkillsLoader) -> None:
    store = store_mod.AppSkillStore(loader, APP)
    store.create("weekly", _body("weekly"))
    _approve(loader, APP, "weekly")
    first = store_mod.content_hash(_body("weekly"))

    entry = store.update("weekly", _body("weekly", "Changed."), first)
    assert entry["status"] == store_mod.STATUS_PENDING
    assert entry["liveHash"] == first
    assert _catalog(loader)[f"{APP}/user/weekly"] == _body("weekly")

    detail = store.pending_detail("weekly")
    assert detail is not None and detail["kind"] == "update"
    assert "+Changed." in detail["update_preview"]["diff"]
    _approve(loader, APP, "weekly")
    assert _catalog(loader)[f"{APP}/user/weekly"] == _body("weekly", "Changed.")


def test_an_update_on_a_stale_base_is_refused(loader: SkillsLoader) -> None:
    store = store_mod.AppSkillStore(loader, APP)
    store.create("weekly", _body("weekly"))
    with pytest.raises(store_mod.AppSkillError) as err:
        store.update("weekly", _body("weekly", "x"), "0" * 64)
    assert (err.value.code, err.value.status) == ("hash_mismatch", 409)
    # The pending head is the base while it waits: an app may revise its candidate.
    head = store_mod.content_hash(_body("weekly"))
    assert store.update("weekly", _body("weekly", "y"), head)["hash"] == store_mod.content_hash(
        _body("weekly", "y")
    )


def test_an_update_back_to_the_live_body_drops_the_candidate(loader: SkillsLoader) -> None:
    store = store_mod.AppSkillStore(loader, APP)
    store.create("weekly", _body("weekly"))
    _approve(loader, APP, "weekly")
    live = store_mod.content_hash(_body("weekly"))
    store.update("weekly", _body("weekly", "x"), live)
    entry = store.update("weekly", _body("weekly"), store_mod.content_hash(_body("weekly", "x")))
    assert entry["status"] == store_mod.STATUS_LIVE
    assert store.pending_row("weekly") is None


def test_a_dismissal_keeps_the_live_body_and_tells_the_app(loader: SkillsLoader) -> None:
    store = store_mod.AppSkillStore(loader, APP)
    store.create("weekly", _body("weekly"))
    _approve(loader, APP, "weekly")
    store.update("weekly", _body("weekly", "x"), store_mod.content_hash(_body("weekly")))
    assert store.dismiss("weekly", store_mod.content_hash(_body("weekly", "x"))) is True
    entry = store.entry("weekly")
    assert entry is not None and entry["status"] == store_mod.STATUS_DISMISSED
    assert entry["hash"] == entry["liveHash"]
    assert _catalog(loader)[f"{APP}/user/weekly"] == _body("weekly")
    # The app's next write clears the mark.
    store.update("weekly", _body("weekly", "z"), entry["liveHash"])
    assert store.entry("weekly")["status"] == store_mod.STATUS_PENDING  # type: ignore[index]


def test_a_dismissed_create_leaves_nothing_live(loader: SkillsLoader) -> None:
    store = store_mod.AppSkillStore(loader, APP)
    store.create("weekly", _body("weekly"))
    store.dismiss("weekly", None)
    entry = store.entry("weekly")
    assert entry is not None and entry["status"] == "dismissed" and entry["live"] is False
    assert f"{APP}/user/weekly" not in _catalog(loader)


def test_dismissal_records_are_capped_oldest_first(
    loader: SkillsLoader, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(store_mod, "MAX_DISMISSED_PER_APP", 2)
    store = store_mod.AppSkillStore(loader, APP)
    stamps = iter(
        ["2026-12-01T00:00:00+00:00", "2026-12-02T00:00:00+00:00", "2026-12-03T00:00:00+00:00"]
    )
    monkeypatch.setattr(store_mod, "_now_iso", lambda: next(stamps, "2026-12-09T00:00:00+00:00"))
    for slug in ("one", "two", "three"):
        store.create(slug, _body(slug))
        store.dismiss(slug, None)
    dismissed = loader._dir / APP / "user" / ".dismissed"
    assert sorted(p.name for p in dismissed.iterdir()) == ["three.json", "two.json"]
    # A record beside a live body is that skill's, and never counts or goes.
    store.create("kept", _body("kept"))
    _approve(loader, APP, "kept")
    store.update("kept", _body("kept", "x"), store_mod.content_hash(_body("kept")))
    store.dismiss("kept", None)
    assert (dismissed / "kept.json").is_file()


def test_an_approval_of_bytes_nobody_read_is_refused(loader: SkillsLoader) -> None:
    store = store_mod.AppSkillStore(loader, APP)
    store.create("weekly", _body("weekly"))
    with pytest.raises(PendingApprovalRefused) as err:
        store.approve("weekly", "0" * 64)
    assert err.value.reason == "content_changed"
    assert f"{APP}/user/weekly" not in _catalog(loader)


def test_an_approval_never_replaces_a_live_body_changed_after_the_review(
    loader: SkillsLoader,
) -> None:
    store = store_mod.AppSkillStore(loader, APP)
    created = store.create("weekly", _body("weekly"))
    _approve(loader, APP, "weekly")
    store.update("weekly", _body("weekly", "the app's change"), created["hash"])
    detail = store.pending_detail("weekly")  # the owner reads the diff
    assert detail is not None
    live = loader._dir / APP / "user" / "weekly" / "SKILL.md"
    live.write_bytes(_body("weekly", "the owner's edit").encode("utf-8"))
    with pytest.raises(PendingApprovalRefused) as err:
        store.approve("weekly", detail["content_sha256"])
    assert err.value.reason == "content_changed"
    assert live.read_text("utf-8") == _body("weekly", "the owner's edit")
    # A fresh read shows the owner's edit in the diff, and approves.
    fresh = store.pending_detail("weekly")
    assert fresh is not None and "the owner's edit" in fresh["update_preview"]["diff"]
    store.approve("weekly", fresh["content_sha256"])
    assert live.read_text("utf-8") == _body("weekly", "the app's change")


def test_an_approved_skill_is_written_without_line_ending_translation(
    loader: SkillsLoader, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The by-name floor Windows takes writes LF as given, so the app's hash matches."""
    from kiro_crew import skills as sk

    monkeypatch.setattr(sk, "_DIR_FD_SUPPORTED", False)
    opened: list[dict[str, Any]] = []
    real_open = Path.open

    def spy(self: Path, *args: Any, **kwargs: Any) -> Any:
        if self.name == "SKILL.md" and args[:1] == ("x",):
            opened.append(kwargs)
        return real_open(self, *args, **kwargs)

    monkeypatch.setattr(Path, "open", spy)
    store = store_mod.AppSkillStore(loader, APP)
    created = store.create("weekly", _body("weekly"))
    _approve(loader, APP, "weekly")
    assert [o.get("newline") for o in opened] == [""]
    entry = store.entry("weekly")
    assert entry is not None and entry["liveHash"] == created["hash"]


def test_turning_off_removes_context_and_needs_no_approval(loader: SkillsLoader) -> None:
    store = store_mod.AppSkillStore(loader, APP)
    store.create("weekly", _body("weekly"))
    _approve(loader, APP, "weekly")
    entry = store.set_enabled("weekly", False)
    assert entry["enabled"] is False and entry["status"] == "live"
    assert f"{APP}/user/weekly" not in _catalog(loader)
    assert store.set_enabled("weekly", True)["enabled"] is True
    assert _catalog(loader)[f"{APP}/user/weekly"] == _body("weekly")


def test_turning_off_keeps_the_whole_folder_and_turning_on_brings_it_back(
    loader: SkillsLoader,
) -> None:
    store = store_mod.AppSkillStore(loader, APP)
    store.create("weekly", _body("weekly"))
    _approve(loader, APP, "weekly")
    notes = loader._dir / APP / "user" / "weekly" / "notes.md"
    notes.write_text("the owner's notes", "utf-8")
    store.set_enabled("weekly", False)
    assert not (loader._dir / APP / "user" / "weekly").exists()
    assert f"{APP}/user/weekly" not in _catalog(loader)
    store.set_enabled("weekly", True)
    assert notes.read_text("utf-8") == "the owner's notes"
    assert _catalog(loader)[f"{APP}/user/weekly"] == _body("weekly")


def test_turning_off_over_the_owners_nested_skills_is_refused_and_touches_nothing(
    loader: SkillsLoader,
) -> None:
    store = store_mod.AppSkillStore(loader, APP)
    store.create("weekly", _body("weekly"))
    _approve(loader, APP, "weekly")
    nested = loader._dir / APP / "user" / "weekly" / "mine"
    nested.mkdir()
    (nested / "SKILL.md").write_bytes(_body("mine").encode("utf-8"))
    with pytest.raises(store_mod.AppSkillError) as err:
        store.set_enabled("weekly", False)
    assert err.value.code == "app_skill_has_nested"
    assert (nested / "SKILL.md").is_file()
    assert not (loader._dir / APP / "user" / ".disabled" / "weekly").exists()
    entry = store.entry("weekly")
    assert entry is not None and entry["enabled"] is True


def test_deleting_a_turned_off_skill_over_the_owners_nested_skills_is_refused(
    loader: SkillsLoader,
) -> None:
    store = store_mod.AppSkillStore(loader, APP)
    store.create("weekly", _body("weekly"))
    _approve(loader, APP, "weekly")
    store.set_enabled("weekly", False)
    parked = loader._dir / APP / "user" / ".disabled" / "weekly"
    (parked / "mine").mkdir()
    (parked / "mine" / "SKILL.md").write_bytes(_body("mine").encode("utf-8"))
    with pytest.raises(store_mod.AppSkillError) as err:
        store.delete("weekly")
    assert err.value.code == "app_skill_has_nested"
    assert (parked / "mine" / "SKILL.md").is_file() and (parked / "SKILL.md").is_file()


def test_a_credential_the_owner_put_in_a_live_skill_never_reaches_the_app(
    loader: SkillsLoader,
) -> None:
    from kiro_crew.testing.synthetic_credentials import github_classic  # noqa: PLC0415

    store = store_mod.AppSkillStore(loader, APP)
    store.create("weekly", _body("weekly"))
    _approve(loader, APP, "weekly")
    token = github_classic()
    live = loader._dir / APP / "user" / "weekly" / "SKILL.md"
    live.write_text(
        f"---\nname: weekly\ndescription: use {token}\ntriggers: {token}\n---\nbody\n", "utf-8"
    )
    [entry] = store.list()
    assert entry["description"].startswith("use ")
    assert token not in json.dumps(entry)


def test_turning_on_never_replaces_a_skill_the_owner_made_meanwhile(
    loader: SkillsLoader,
) -> None:
    store = store_mod.AppSkillStore(loader, APP)
    store.create("weekly", _body("weekly"))
    _approve(loader, APP, "weekly")
    store.set_enabled("weekly", False)
    mine = _owners_skill(loader, "weekly")
    with pytest.raises(store_mod.AppSkillError) as err:
        store.set_enabled("weekly", True)
    assert err.value.code == "app_skill_slug_taken"
    assert mine.read_text("utf-8") == _body("weekly", "the owner's own")


def test_only_an_approved_skill_can_be_turned_on_or_off(loader: SkillsLoader) -> None:
    store = store_mod.AppSkillStore(loader, APP)
    store.create("weekly", _body("weekly"))
    with pytest.raises(store_mod.AppSkillError) as err:
        store.set_enabled("weekly", False)
    assert err.value.code == "app_skill_not_live"


def test_an_approved_update_to_a_turned_off_skill_stays_off(loader: SkillsLoader) -> None:
    store = store_mod.AppSkillStore(loader, APP)
    store.create("weekly", _body("weekly"))
    _approve(loader, APP, "weekly")
    store.set_enabled("weekly", False)
    store.update("weekly", _body("weekly", "x"), store_mod.content_hash(_body("weekly")))
    _approve(loader, APP, "weekly")
    assert f"{APP}/user/weekly" not in _catalog(loader)
    store.set_enabled("weekly", True)
    assert _catalog(loader)[f"{APP}/user/weekly"] == _body("weekly", "x")


def test_a_delete_removes_every_trace(loader: SkillsLoader) -> None:
    store = store_mod.AppSkillStore(loader, APP)
    store.create("weekly", _body("weekly"))
    _approve(loader, APP, "weekly")
    store.update("weekly", _body("weekly", "x"), store_mod.content_hash(_body("weekly")))
    assert store.delete("weekly") is True
    assert store.entry("weekly") is None
    assert f"{APP}/user/weekly" not in _catalog(loader)
    assert store.delete("weekly") is False


def test_the_per_app_cap_answers_429(loader: SkillsLoader, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(store_mod, "MAX_SKILLS_PER_APP", 2)
    store = store_mod.AppSkillStore(loader, APP)
    store.create("one", _body("one"))
    store.create("two", _body("two"))
    with pytest.raises(store_mod.AppSkillError) as err:
        store.create("three", _body("three"))
    assert (err.value.code, err.value.status) == ("app_skill_limit", 429)
    # Another app's cap is its own.
    store_mod.AppSkillStore(loader, OTHER).create("three", _body("three"))


def test_a_second_create_of_one_slug_is_refused(loader: SkillsLoader) -> None:
    store = store_mod.AppSkillStore(loader, APP)
    store.create("weekly", _body("weekly"))
    with pytest.raises(store_mod.AppSkillError) as err:
        store.create("weekly", _body("weekly"))
    assert err.value.code == "app_skill_exists"


def test_one_apps_skills_are_not_another_apps(loader: SkillsLoader) -> None:
    store_mod.AppSkillStore(loader, APP).create("weekly", _body("weekly"))
    other = store_mod.AppSkillStore(loader, OTHER)
    assert other.list() == []
    with pytest.raises(store_mod.AppSkillError):
        other.update("weekly", _body("weekly"), store_mod.content_hash(_body("weekly")))
    assert other.delete("weekly") is False
    assert store_mod.AppSkillStore(loader, APP).entry("weekly") is not None


@pytest.mark.parametrize("which", ["app", "user", "pending", "disabled", "dismissed"])
def test_a_link_planted_in_the_namespace_is_refused(
    loader: SkillsLoader, tmp_path: Path, which: str
) -> None:
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    root = loader._dir
    root.mkdir(parents=True, exist_ok=True)
    if which == "app":
        make_dir_link(root / APP, elsewhere)
    elif which == "user":
        (root / APP).mkdir()
        make_dir_link(root / APP / "user", elsewhere)
    else:
        (root / APP / "user").mkdir(parents=True)
        make_dir_link(root / APP / "user" / f".{which}", elsewhere)
    with pytest.raises(store_mod.AppSkillError) as err:
        store_mod.AppSkillStore(loader, APP).create("weekly", _body("weekly"))
    assert err.value.code == "namespace_unavailable"
    assert list(elsewhere.iterdir()) == []


@pytest.mark.parametrize(
    ("which", "name"),
    [("pending", "weekly.md"), ("disabled", "weekly/SKILL.md"), ("dismissed", "weekly.json")],
)
def test_a_delete_never_removes_through_a_linked_state_folder(
    loader: SkillsLoader, tmp_path: Path, which: str, name: str
) -> None:
    """A state folder linked elsewhere is refused, and the file it reaches stays."""
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    victim = elsewhere / name
    victim.parent.mkdir(parents=True, exist_ok=True)
    victim.write_text("not the app's", encoding="utf-8")
    ns = loader._dir / APP / "user"
    ns.mkdir(parents=True)
    make_dir_link(ns / f".{which}", elsewhere)
    with pytest.raises(store_mod.AppSkillError) as err:
        store_mod.AppSkillStore(loader, APP).delete("weekly")
    assert err.value.code == "namespace_unavailable"
    assert victim.read_text(encoding="utf-8") == "not the app's"


def test_a_state_file_is_never_removed_through_a_linked_folder(tmp_path: Path) -> None:
    """The no-follow remove screens the folder itself, whatever the caller checked."""
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    victim = elsewhere / "weekly.json"
    victim.write_text("{}", encoding="utf-8")
    make_dir_link(tmp_path / ".dismissed", elsewhere)
    with pytest.raises(store_mod.AppSkillError) as err:
        store_mod._remove_file(tmp_path / ".dismissed" / "weekly.json")
    assert err.value.code == "namespace_unavailable"
    assert victim.exists()
    assert store_mod._remove_file(tmp_path / "absent" / "weekly.json") is False


def test_a_state_file_that_is_a_link_or_too_large_reads_as_absent(
    loader: SkillsLoader, tmp_path: Path
) -> None:
    store = store_mod.AppSkillStore(loader, APP)
    store.create("weekly", _body("weekly"))
    pending = loader._dir / APP / "user" / ".pending"
    outside = tmp_path / "outside.md"
    outside.write_bytes(_body("linked").encode("utf-8"))
    (pending / "weekly.md").unlink()
    try:
        (pending / "weekly.md").symlink_to(outside)
    except OSError:
        pytest.skip("this host cannot make a file link")
    assert store._pending("weekly") is None
    (pending / "weekly.md").unlink()
    (pending / "weekly.md").write_bytes(b"x" * (store_mod.MAX_CONTENT_BYTES + 1))
    assert store._pending("weekly") is None


def _owners_skill(loader: SkillsLoader, slug: str) -> Path:
    """A skill the owner keeps at ``<app>/user/<slug>``, written by hand, not by the app."""
    folder = loader._dir / APP / "user" / slug
    folder.mkdir(parents=True)
    (folder / "SKILL.md").write_bytes(_body(slug, "the owner's own").encode("utf-8"))
    return folder / "SKILL.md"


def test_a_skill_the_owner_keeps_in_the_namespace_is_never_the_apps(
    loader: SkillsLoader,
) -> None:
    store = store_mod.AppSkillStore(loader, APP)
    store.create("weekly", _body("weekly"))
    mine = _owners_skill(loader, "mine")
    assert [e["slug"] for e in store.list()] == ["weekly"]
    assert store.entry("mine") is None
    with pytest.raises(store_mod.AppSkillError) as err:
        store.create("mine", _body("mine"))
    assert (err.value.code, err.value.status) == ("app_skill_slug_taken", 409)
    with pytest.raises(store_mod.AppSkillError) as err:
        store.set_enabled("mine", False)
    assert err.value.code == "app_skill_not_live"
    assert store.delete("mine") is False
    assert mine.read_text("utf-8") == _body("mine", "the owner's own")


def test_an_approval_never_replaces_a_skill_the_owner_made_at_the_same_path(
    loader: SkillsLoader,
) -> None:
    store = store_mod.AppSkillStore(loader, APP)
    store.create("weekly", _body("weekly"))
    detail = store.pending_detail("weekly")
    assert detail is not None
    mine = _owners_skill(loader, "weekly")
    with pytest.raises(PendingApprovalRefused) as err:
        store.approve("weekly", detail["content_sha256"])
    assert err.value.reason == "live_exists"
    assert mine.read_text("utf-8") == _body("weekly", "the owner's own")


def test_an_uninstall_moves_only_the_apps_skills(loader: SkillsLoader) -> None:
    store = store_mod.AppSkillStore(loader, APP)
    store.create("weekly", _body("weekly"))
    _approve(loader, APP, "weekly")
    mine = _owners_skill(loader, "mine")
    dest = store_mod.backup_and_remove(loader._dir, APP, loader._dir / store_mod.BACKUPS_DIR_NAME)
    assert dest is not None and (dest / "weekly" / "SKILL.md").is_file()
    assert not (dest / "mine").exists()
    assert mine.read_text("utf-8") == _body("mine", "the owner's own")
    assert not (loader._dir / APP / "user" / "weekly").exists()


def test_a_skill_the_owner_remade_at_the_apps_old_path_is_the_owners(
    loader: SkillsLoader,
) -> None:
    import shutil

    store = store_mod.AppSkillStore(loader, APP)
    store.create("weekly", _body("weekly"))
    _approve(loader, APP, "weekly")
    shutil.rmtree(loader._dir / APP / "user" / "weekly")  # the owner deletes it
    mine = _owners_skill(loader, "weekly")  # and makes their own there
    assert store.entry("weekly") is None
    assert store.delete("weekly") is False
    with pytest.raises(store_mod.AppSkillError) as err:
        store.set_enabled("weekly", False)
    assert err.value.code == "app_skill_not_live"
    assert mine.read_text("utf-8") == _body("weekly", "the owner's own")


def test_an_uninstall_never_follows_a_linked_app_folder(
    loader: SkillsLoader, tmp_path: Path
) -> None:
    elsewhere = tmp_path / "elsewhere"
    (elsewhere / "user" / ".pending").mkdir(parents=True)
    (elsewhere / "user" / ".pending" / "weekly.md").write_text("not the app's", "utf-8")
    loader._dir.mkdir(parents=True, exist_ok=True)
    make_dir_link(loader._dir / APP, elsewhere)
    backups = loader._dir / store_mod.BACKUPS_DIR_NAME
    assert store_mod.backup_and_remove(loader._dir, APP, backups) is None
    assert (elsewhere / "user" / ".pending" / "weekly.md").read_text("utf-8") == "not the app's"
    assert not backups.exists()


def test_an_uninstall_leaves_the_owners_nested_skills_at_their_paths(
    loader: SkillsLoader,
) -> None:
    store = store_mod.AppSkillStore(loader, APP)
    store.create("weekly", _body("weekly"))
    _approve(loader, APP, "weekly")
    nested = loader._dir / APP / "user" / "weekly" / "mine"
    nested.mkdir()
    (nested / "SKILL.md").write_bytes(_body("mine").encode("utf-8"))
    dest = store_mod.backup_and_remove(loader._dir, APP, loader._dir / store_mod.BACKUPS_DIR_NAME)
    assert dest is not None
    assert (dest / "weekly" / "SKILL.md").read_text("utf-8") == _body("weekly")
    assert (nested / "SKILL.md").read_text("utf-8") == _body("mine")
    assert f"{APP}/user/weekly/mine" in _catalog(loader)
    assert f"{APP}/user/weekly" not in _catalog(loader)


def test_a_backup_that_fails_midway_puts_back_what_moved(
    loader: SkillsLoader, monkeypatch: pytest.MonkeyPatch
) -> None:
    import shutil

    store = store_mod.AppSkillStore(loader, APP)
    store.create("weekly", _body("weekly"))
    _approve(loader, APP, "weekly")
    store.create("draft", _body("draft"))
    real_move = shutil.move
    calls: list[str] = []

    def flaky(src: str, dst: str) -> Any:
        calls.append(src)
        if len(calls) == 2:
            raise OSError("disk full")
        return real_move(src, dst)

    monkeypatch.setattr(store_mod.shutil, "move", flaky)
    with pytest.raises(OSError):
        store_mod.backup_and_remove(loader._dir, APP, loader._dir / store_mod.BACKUPS_DIR_NAME)
    monkeypatch.setattr(store_mod.shutil, "move", real_move)
    assert _catalog(loader)[f"{APP}/user/weekly"] == _body("weekly")
    assert store.entry("draft")["status"] == store_mod.STATUS_PENDING  # type: ignore[index]


def test_a_failed_uninstall_puts_the_apps_skills_back(
    loader: SkillsLoader, monkeypatch: pytest.MonkeyPatch, rows: _Sel
) -> None:
    from kiro_crew.apps import bridges, manager, manager_records, manager_uninstall
    from kiro_crew.apps.manager_records import InstalledApp

    monkeypatch.setattr(bridges, "_skills_dir", lambda: loader._dir)
    monkeypatch.setattr(manager, "sel", lambda: rows)
    store_mod.AppSkillStore(loader, APP).create("weekly", _body("weekly"))
    _approve(loader, APP, "weekly")
    manager_records.app_dir(APP).mkdir(parents=True, exist_ok=True)
    manager_records._write_installed(
        APP,
        InstalledApp(name=APP, version="1.0.0", enabled=True, installedAt="2026-11-08T00:00:00Z"),
    )
    (manager_records.app_dir(APP) / "data").mkdir()
    # A linked data directory refuses the uninstall after the skills moved out.
    real_is_link = manager_uninstall.platform_compat.is_link_or_junction
    monkeypatch.setattr(
        manager_uninstall.platform_compat,
        "is_link_or_junction",
        lambda path: Path(path).name == "data" or real_is_link(path),
    )
    restored: list[Any] = []
    real_restore = manager_uninstall._restore_own_skills

    def spy(name: str, backup: Any) -> None:
        restored.append(backup)
        real_restore(name, backup)

    monkeypatch.setattr(manager_uninstall, "_restore_own_skills", spy)
    assert not manager_uninstall.uninstall_app(APP, keep_data=True).ok
    assert len(restored) == 1 and restored[0] is not None  # they had moved out first
    assert _catalog(loader)[f"{APP}/user/weekly"] == _body("weekly")
    backups = loader._dir / store_mod.BACKUPS_DIR_NAME
    assert not backups.exists() or list(backups.iterdir()) == []


def test_the_app_agents_skill_glob_matches_its_own_skills(loader: SkillsLoader) -> None:
    from kiro_crew.skill_runtime.catalog import _matches_any

    store = store_mod.AppSkillStore(loader, APP)
    store.create("weekly", _body("weekly"))
    _approve(loader, APP, "weekly")
    path = str(loader._dir / APP / "user" / "weekly" / "SKILL.md")
    assert _matches_any(path, [str(loader._dir / APP / "*" / "SKILL.md")])
    assert _matches_any(path, [str(loader._dir / APP / "user" / "*" / "SKILL.md")])
    assert not _matches_any(path, [str(loader._dir / OTHER / "*" / "SKILL.md")])


def test_an_uninstall_backs_the_folder_up_and_out_of_the_catalog(loader: SkillsLoader) -> None:
    store = store_mod.AppSkillStore(loader, APP)
    store.create("weekly", _body("weekly"))
    _approve(loader, APP, "weekly")
    backups = loader._dir / store_mod.BACKUPS_DIR_NAME
    dest = store_mod.backup_and_remove(loader._dir, APP, backups)
    assert dest is not None and (dest / "weekly" / "SKILL.md").read_text("utf-8") == _body("weekly")
    assert not (loader._dir / APP).exists()
    assert f"{APP}/user/weekly" not in _catalog(loader)
    assert store_mod.backup_and_remove(loader._dir, APP, backups) is None


# --- the grant -------------------------------------------------------------------


@pytest.mark.parametrize(
    ("declared", "approved", "enabled", "expected"),
    [
        ("own", True, True, ""),
        ("own", True, False, store_mod.NOT_ENABLED),
        ("own", False, True, store_mod.NOT_APPROVED),
        ("", True, True, store_mod.NOT_DECLARED),
    ],
)
def test_the_grant_needs_the_declaration_the_approval_and_the_owners_enable(
    monkeypatch: pytest.MonkeyPatch, declared: str, approved: bool, enabled: bool, expected: str
) -> None:
    from kiro_crew.apps import host_exec_grants, manager

    manifest = SimpleNamespace(permissions=Permissions(skills=declared))
    monkeypatch.setattr(manager, "get_app_manifest", lambda name: manifest)
    monkeypatch.setattr(host_exec_grants, "host_exec_granted", lambda name: enabled)
    held = ["own"] if approved else []
    monkeypatch.setattr(manager, "staged_app_grants", lambda name, family, read: held)
    assert store_mod.grant_refusal(APP) == expected


def _app_source(root: Path, version: str, *, declares: bool) -> Path:
    source = root / f"v{version}"
    source.mkdir()
    permissions = {"skills": "own"} if declares else {}
    manifest = {
        "name": APP,
        "version": version,
        "displayName": "Quartizo",
        "description": "x",
        "permissions": permissions,
    }
    (source / "app.json").write_text(json.dumps(manifest), encoding="utf-8")
    return source


@pytest.fixture()
def installs(monkeypatch: pytest.MonkeyPatch) -> None:
    from kiro_crew.apps import execution, host_exec_grants

    monkeypatch.setattr(execution, "third_party_execution_allowed", lambda: True)
    monkeypatch.setattr(host_exec_grants, "host_exec_granted", lambda name: True)


def test_an_install_approves_the_grant(tmp_path: Path, installs: None) -> None:
    from kiro_crew.apps import manager

    installed = manager.install_app(_app_source(tmp_path, "1.0.0", declares=True))
    assert installed.ok, installed.error
    assert manager.enable_app(APP).ok
    row = manager.get_app(APP)
    assert row is not None and row["skillsGrant"] == {"approved": True, "staged": False}
    assert manager.approved_manifest_permissions(row)["skills"] == "own"
    assert store_mod.grant_refusal(APP) == ""


def test_an_enabled_app_that_adds_the_permission_waits_for_the_owner(
    tmp_path: Path, installs: None
) -> None:
    """The enable the owner gave before the app declared it approves nothing new."""
    from kiro_crew.apps import manager

    installed = manager.install_app(_app_source(tmp_path, "1.0.0", declares=False))
    assert installed.ok, installed.error
    assert manager.enable_app(APP).ok
    assert "skillsGrant" not in (manager.get_app(APP) or {})
    updated = manager.update_app(_app_source(tmp_path, "2.0.0", declares=True))
    assert updated.ok, updated.error
    row = manager.get_app(APP)
    assert row is not None and row["skillsGrant"] == {"approved": False, "staged": True}
    assert store_mod.grant_refusal(APP) == store_mod.NOT_APPROVED
    approved = manager.enable_app(APP, grants_consent={"skills": ["own"]})
    assert approved.ok, approved.error
    assert store_mod.grant_refusal(APP) == ""


def test_a_self_registering_app_that_adds_the_permission_waits_for_the_owner(
    installs: None,
) -> None:
    from kiro_crew.apps import manager

    base = {"name": APP, "version": "1.0.0", "displayName": "Quartizo", "description": "x"}
    first = manager.register_external_app(APP, "1.0.0", "Quartizo", manifest_data=base)
    assert first.ok, first.error
    assert manager.enable_app(APP).ok
    declares = {**base, "permissions": {"skills": "own"}}
    again = manager.register_external_app(APP, "1.0.0", "Quartizo", manifest_data=declares)
    assert again.ok, again.error
    assert store_mod.grant_refusal(APP) == store_mod.NOT_APPROVED


def test_an_unreadable_grant_is_no_grant(monkeypatch: pytest.MonkeyPatch) -> None:
    from kiro_crew.apps import manager

    def boom(name: str) -> None:
        raise OSError("unreadable")

    monkeypatch.setattr(manager, "get_app_manifest", boom)
    assert store_mod.grant_refusal(APP) == store_mod.NOT_ENABLED


# --- the routes ------------------------------------------------------------------


class _Sel:
    def __init__(self) -> None:
        self.api: list[dict[str, Any]] = []

    def log_api_access(self, **kwargs: Any) -> None:
        self.api.append(kwargs)

    def log_tool_invocation(self, **kwargs: Any) -> None:
        pass


@web.middleware
async def _identity(request: web.Request, handler: Any) -> web.StreamResponse:
    kind = request.headers.get("X-Test-Caller", "")
    if kind == "app":
        request["app"] = request.headers["X-Test-App"]
        request["auth_token"] = "signed-app-token"
    elif kind == "internal":
        request["internal_auth"] = True
        request["app"] = request.headers["X-Test-App"]
        request["auth_token"] = "signed-app-token"
    elif kind == "owner":
        request["app"] = ""
        request["user"] = "U_OWNER"
        request["auth_token"] = "signed-dashboard-token"
    return await handler(request)


@pytest.fixture()
def granted(monkeypatch: pytest.MonkeyPatch) -> set[str]:
    on = {APP}
    monkeypatch.setattr(
        store_mod, "grant_refusal", lambda name: "" if name in on else store_mod.NOT_DECLARED
    )
    return on


@pytest.fixture()
def rows(monkeypatch: pytest.MonkeyPatch) -> _Sel:
    sink = _Sel()
    monkeypatch.setattr("kiro_crew.sel.sel", lambda: sink)
    return sink


@pytest_asyncio.fixture
async def client(loader: SkillsLoader, granted: set[str], rows: _Sel) -> AsyncIterator[TestClient]:
    app = web.Application(middlewares=[_identity])
    app["state"] = SimpleNamespace(context_builder=SimpleNamespace(skills=loader))
    routes_mod.register_app_owned_skill_routes(app)
    test_client = TestClient(TestServer(app))
    await test_client.start_server()
    try:
        yield test_client
    finally:
        await test_client.close()


def _as(app: str, kind: str = "app") -> dict[str, str]:
    return {"X-Test-Caller": kind, "X-Test-App": app}


@pytest.mark.asyncio
async def test_the_app_drives_its_skills_through_the_routes(
    client: TestClient, loader: SkillsLoader, rows: _Sel
) -> None:
    base = f"/api/apps/{APP}/skills"
    resp = await client.post(
        base, json={"slug": "weekly", "content": _body("weekly")}, headers=_as(APP)
    )
    assert resp.status == 201, await resp.text()
    created = await resp.json()
    assert created["status"] == "pending"

    resp = await client.get(base, headers=_as(APP))
    assert [s["slug"] for s in (await resp.json())["skills"]] == ["weekly"]

    _approve(loader, APP, "weekly")
    resp = await client.put(
        f"{base}/weekly",
        json={"content": _body("weekly", "x"), "base_hash": "0" * 64},
        headers=_as(APP),
    )
    assert resp.status == 409 and (await resp.json())["code"] == "hash_mismatch"
    resp = await client.put(
        f"{base}/weekly",
        json={"content": _body("weekly", "x"), "base_hash": created["hash"]},
        headers=_as(APP),
    )
    assert resp.status == 200 and (await resp.json())["status"] == "pending"

    resp = await client.post(f"{base}/weekly/enabled", json={"enabled": False}, headers=_as(APP))
    assert resp.status == 200 and (await resp.json())["enabled"] is False

    resp = await client.delete(f"{base}/weekly", headers=_as(APP))
    assert resp.status == 200
    resp = await client.delete(f"{base}/weekly", headers=_as(APP))
    assert resp.status == 404 and (await resp.json())["code"] == "app_skill_not_found"

    operations = [(r["operation"], r["outcome"]) for r in rows.api]
    assert ("apps.skills.create", "allowed") in operations
    assert ("apps.skills.update", "denied") in operations
    assert ("apps.skills.delete", "allowed") in operations


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "headers",
    [
        {},
        _as("", "owner"),
        _as(APP, "internal"),
        _as(OTHER),
    ],
)
async def test_every_caller_but_the_apps_own_token_gets_404(
    client: TestClient, headers: dict[str, str], rows: _Sel
) -> None:
    resp = await client.get(f"/api/apps/{APP}/skills", headers=headers)
    assert resp.status == 404
    resp = await client.post(
        f"/api/apps/{APP}/skills", json={"slug": "w", "content": _body("w")}, headers=headers
    )
    assert resp.status == 404
    assert all(r["outcome"] == "denied" for r in rows.api)


def test_another_apps_token_is_stopped_first_by_the_permissions_api_gate(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Another app's token never reaches the handler's 404 unless it declared the path.

    The scope gate runs before any route: the app's own token passes through its own
    ``/api/apps/<name>`` namespace, another app's is refused ``403
    app_permission_not_declared``. One that declared the path passes the gate and gets
    the handler's 404 (``test_every_caller_but_the_apps_own_token_gets_404``).
    """
    from kiro_crew.dashboard import app_scope_refusal, token_auth_app_scope

    path = f"/api/apps/{APP}/skills"
    monkeypatch.setattr(token_auth_app_scope, "_app_api_allowlist", lambda _name: ())
    assert token_auth_app_scope.app_token_path_allowed(APP, path) is True
    assert token_auth_app_scope.app_token_path_allowed(APP, f"{path}/weekly") is True
    assert token_auth_app_scope.app_token_path_allowed(OTHER, path) is False
    assert token_auth_app_scope.app_token_path_allowed(OTHER, f"{path}/weekly") is False
    refusal = app_scope_refusal.scope_refusal(
        OTHER,
        OTHER,
        path,
        pending_approval=(),
        declared=False,
        enabled=True,
        approval_delay_secs=0,
    )
    assert refusal.code == app_scope_refusal.NOT_DECLARED
    monkeypatch.setattr(token_auth_app_scope, "_app_api_allowlist", lambda _name: (path,))
    assert token_auth_app_scope.app_token_path_allowed(OTHER, path) is True


@pytest.mark.asyncio
async def test_an_app_without_the_grant_gets_403(client: TestClient) -> None:
    resp = await client.get(f"/api/apps/{OTHER}/skills", headers=_as(OTHER))
    assert resp.status == 403
    assert (await resp.json())["code"] == "skills_permission_required"


@pytest.mark.asyncio
async def test_a_bad_body_is_refused_with_its_code(client: TestClient) -> None:
    base = f"/api/apps/{APP}/skills"
    resp = await client.post(base, data=b"not json", headers=_as(APP))
    assert resp.status == 400 and (await resp.json())["code"] == "invalid_json"
    resp = await client.post(base, json={"slug": "Bad", "content": "x"}, headers=_as(APP))
    assert resp.status == 400 and (await resp.json())["code"] == "invalid_slug"
    resp = await client.post(f"{base}/weekly/enabled", json={"enabled": "no"}, headers=_as(APP))
    assert resp.status == 400 and (await resp.json())["code"] == "enabled_required"


@pytest.mark.asyncio
async def test_a_grant_withdrawn_after_the_first_check_stops_the_write(
    client: TestClient, loader: SkillsLoader, monkeypatch: pytest.MonkeyPatch
) -> None:
    answers = iter(["", store_mod.NOT_ENABLED])
    monkeypatch.setattr(store_mod, "grant_refusal", lambda name: next(answers))
    resp = await client.post(
        f"/api/apps/{APP}/skills",
        json={"slug": "weekly", "content": _body("weekly")},
        headers=_as(APP),
    )
    assert resp.status == 403
    assert (await resp.json())["code"] == "skills_permission_required"
    assert store_mod.AppSkillStore(loader, APP).entry("weekly") is None


@pytest.mark.asyncio
async def test_the_store_runs_under_the_apps_record_lock(
    client: TestClient, granted: set[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    from kiro_crew.apps import manager_records

    held: list[int] = []
    real = store_mod.AppSkillStore.list

    def spy(self: store_mod.AppSkillStore) -> list[dict[str, Any]]:
        state = getattr(manager_records._record_lock_state, "held", {}) or {}
        held.append(state.get(APP, 0))
        return real(self)

    monkeypatch.setattr(store_mod.AppSkillStore, "list", spy)
    resp = await client.get(f"/api/apps/{APP}/skills", headers=_as(APP))
    assert resp.status == 200 and held == [1]


def test_skills_is_a_core_segment_of_the_apps_namespace() -> None:
    assert "skills" in CORE_APP_ROUTE_SEGMENTS


# --- the owner's pending queue -----------------------------------------------------


class _Req:
    def __init__(
        self, loader: SkillsLoader, *, match: dict[str, str] | None = None, body: Any = None
    ):
        self.app = {"state": SimpleNamespace(context_builder=SimpleNamespace(skills=loader))}
        self.match_info = match or {}
        self._body = {} if body is None else body
        self.query: dict[str, str] = {}

    async def json(self) -> Any:
        return self._body


@pytest.fixture()
def owner(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(H, "is_owner_dashboard_request", lambda _request: True, raising=False)


def _payload(resp: web.Response) -> Any:
    assert resp.body is not None
    return json.loads(resp.body.decode())  # type: ignore[union-attr]


@pytest.mark.asyncio
async def test_the_queue_lists_an_apps_candidate_with_its_app(
    loader: SkillsLoader, owner: None
) -> None:
    store_mod.AppSkillStore(loader, APP).create("weekly", _body("weekly"))
    rows = _payload(await H.api_skills_pending(_Req(loader)))["pending"]
    row = next(r for r in rows if r["slug"] == store_mod.pending_id(APP, "weekly"))
    assert row["source"] == "app" and row["app"] == APP and row["kind"] == "new"


@pytest.mark.asyncio
async def test_the_queue_skips_a_folder_of_an_app_not_installed(
    loader: SkillsLoader, installed: set[str], owner: None
) -> None:
    store_mod.AppSkillStore(loader, APP).create("weekly", _body("weekly"))
    installed.discard(APP)
    assert _payload(await H.api_skills_pending(_Req(loader)))["pending"] == []


@pytest.mark.asyncio
async def test_the_owner_approves_an_apps_candidate_from_the_queue(
    loader: SkillsLoader, owner: None
) -> None:
    store = store_mod.AppSkillStore(loader, APP)
    store.create("weekly", _body("weekly"))
    _approve(loader, APP, "weekly")
    store.update("weekly", _body("weekly", "x"), store_mod.content_hash(_body("weekly")))
    pid = store_mod.pending_id(APP, "weekly")

    detail = _payload(await H.api_skill_pending_detail(_Req(loader, match={"slug": pid})))
    assert detail["kind"] == "update" and detail["app"] == APP
    assert detail["diff"] and detail["stale_base"] is False
    assert detail["live_body"] == _body("weekly")

    resp = await H.api_skill_pending_approve(
        _Req(loader, match={"slug": pid}, body={"content_sha256": detail["content_sha256"]})
    )
    assert resp.status == 200, resp.body
    assert _payload(resp)["approved"] == f"{APP}/user/weekly"
    assert _catalog(loader)[f"{APP}/user/weekly"] == _body("weekly", "x")


@pytest.mark.asyncio
async def test_an_update_the_live_body_already_matches_can_still_be_approved(
    loader: SkillsLoader, owner: None
) -> None:
    store = store_mod.AppSkillStore(loader, APP)
    store.create("weekly", _body("weekly"))
    _approve(loader, APP, "weekly")
    store.update("weekly", _body("weekly", "x"), store_mod.content_hash(_body("weekly")))
    live = loader._dir / APP / "user" / "weekly" / "SKILL.md"
    live.write_bytes(_body("weekly", "x").encode("utf-8"))  # the owner made the same edit by hand
    pid = store_mod.pending_id(APP, "weekly")
    detail = _payload(await H.api_skill_pending_detail(_Req(loader, match={"slug": pid})))
    assert detail["diff"] == "" and detail["live_body"] == _body("weekly", "x")
    resp = await H.api_skill_pending_approve(
        _Req(loader, match={"slug": pid}, body={"content_sha256": detail["content_sha256"]})
    )
    assert resp.status == 200, resp.body


def test_a_review_reads_the_live_body_once(
    loader: SkillsLoader, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The row, the digest and the diff come from one read, so they cannot disagree."""
    store = store_mod.AppSkillStore(loader, APP)
    store.create("weekly", _body("weekly"))
    _approve(loader, APP, "weekly")
    store.update("weekly", _body("weekly", "x"), store_mod.content_hash(_body("weekly")))
    reads: list[str] = []
    real = store_mod.AppSkillStore._live

    def spy(self: store_mod.AppSkillStore, slug: str) -> Any:
        reads.append(slug)
        return real(self, slug)

    monkeypatch.setattr(store_mod.AppSkillStore, "_live", spy)
    assert store.pending_detail("weekly") is not None
    assert reads == ["weekly"]


@pytest.mark.asyncio
@pytest.mark.parametrize("verdict", ["approve", "dismiss", "dismiss_all"])
async def test_the_owners_verdict_runs_under_the_apps_record_lock(
    loader: SkillsLoader, owner: None, monkeypatch: pytest.MonkeyPatch, verdict: str
) -> None:
    """An uninstall holds this lock, so no verdict lands between its backup and commit."""
    from kiro_crew.apps import manager_records

    store = store_mod.AppSkillStore(loader, APP)
    store.create("weekly", _body("weekly"))
    detail = store.pending_detail("weekly")
    assert detail is not None
    held: list[int] = []
    method = "approve" if verdict == "approve" else "dismiss"
    real = getattr(store_mod.AppSkillStore, method)

    def spy(self: store_mod.AppSkillStore, *args: Any) -> Any:
        held.append((getattr(manager_records._record_lock_state, "held", {}) or {}).get(APP, 0))
        return real(self, *args)

    monkeypatch.setattr(store_mod.AppSkillStore, method, spy)
    pid = store_mod.pending_id(APP, "weekly")
    if verdict == "dismiss_all":
        resp = await H.api_skills_pending_dismiss_all(_Req(loader, body={"slugs": [pid]}))
    else:
        handler = getattr(H, f"api_skill_pending_{verdict}")
        body = {"content_sha256": detail["content_sha256"]}
        resp = await handler(_Req(loader, match={"slug": pid}, body=body))
    assert resp.status == 200, resp.body
    assert held == [1]


@pytest.mark.asyncio
async def test_a_stale_approval_from_the_queue_is_409(loader: SkillsLoader, owner: None) -> None:
    store_mod.AppSkillStore(loader, APP).create("weekly", _body("weekly"))
    pid = store_mod.pending_id(APP, "weekly")
    resp = await H.api_skill_pending_approve(
        _Req(loader, match={"slug": pid}, body={"content_sha256": "0" * 64})
    )
    assert resp.status == 409 and _payload(resp)["code"] == "pending_skill_changed"
    resp = await H.api_skill_pending_approve(
        _Req(
            loader, match={"slug": store_mod.pending_id(APP, "nope")}, body={"content_sha256": "a"}
        )
    )
    assert resp.status == 404


@pytest.mark.asyncio
async def test_the_owner_dismisses_from_the_queue(loader: SkillsLoader, owner: None) -> None:
    store = store_mod.AppSkillStore(loader, APP)
    store.create("one", _body("one"))
    store.create("two", _body("two"))
    store.create("three", _body("three"))
    resp = await H.api_skill_pending_dismiss(
        _Req(loader, match={"slug": store_mod.pending_id(APP, "one")})
    )
    assert resp.status == 200
    resp = await H.api_skills_pending_dismiss_all(
        _Req(loader, body={"slugs": [store_mod.pending_id(APP, "two")]})
    )
    assert _payload(resp)["dismissed_count"] == 1
    statuses = {e["slug"]: e["status"] for e in store.list()}
    assert statuses == {"one": "dismissed", "two": "dismissed", "three": "pending"}


@pytest.mark.asyncio
async def test_a_non_owner_cannot_approve_an_apps_candidate(
    loader: SkillsLoader, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(H, "is_owner_dashboard_request", lambda _request: False, raising=False)
    store_mod.AppSkillStore(loader, APP).create("weekly", _body("weekly"))
    detail = store_mod.AppSkillStore(loader, APP).pending_detail("weekly")
    assert detail is not None
    resp = await H.api_skill_pending_approve(
        _Req(
            loader,
            match={"slug": store_mod.pending_id(APP, "weekly")},
            body={"content_sha256": detail["content_sha256"]},
        )
    )
    assert resp.status == 403
    assert f"{APP}/user/weekly" not in _catalog(loader)


# --- the manifest permission --------------------------------------------------------


@pytest.mark.parametrize(
    ("raw", "value", "bad"),
    [
        ("own", "own", False),
        (None, "", False),
        ("", "", False),
        ("all", "", True),
        (True, "", True),
    ],
)
def test_only_own_grants(raw: Any, value: str, bad: bool) -> None:
    data = {} if raw is None else {"skills": raw}
    perms = Permissions.from_dict(data)
    assert (perms.skills, perms.bad_skills) == (value, bad)
    assert perms.to_dict().get("skills") == (value or None)
    assert any("permissions.skills" in e for e in perms.list_errors()) is bad


def _manifest(**permissions: Any) -> AppManifest:
    return AppManifest.from_dict(
        {
            "name": APP,
            "version": "1.0.0",
            "displayName": "Quartizo",
            "description": "d",
            "author": "a",
            "license": "MIT",
            "permissions": permissions,
        }
    )


def test_an_update_that_adds_skills_waits_for_the_owner() -> None:
    from kiro_crew.apps.update_consent import widened_permissions

    assert "skills" in widened_permissions(Permissions(), Permissions(skills="own"))
    assert "skills" not in widened_permissions(Permissions(skills="own"), Permissions(skills="own"))
    assert "skills" in widened_permissions(None, Permissions(skills="own"))


def test_the_install_summary_names_it() -> None:
    from kiro_crew.apps.permissions import format_permissions_summary

    assert "Skills:" in format_permissions_summary(_manifest(skills="own"))
    assert "Skills:" not in format_permissions_summary(_manifest())


@pytest.mark.parametrize("name", ["user", "User", "USER", "user.", "user "])
def test_a_packaged_skill_named_user_is_refused_with_the_permission(name: str) -> None:
    manifest = _manifest(skills="own")
    manifest.skills = [f"skills/{name}"]
    assert any('named "user"' in e for e in manifest.validate())
    manifest.permissions = Permissions()
    assert not any('named "user"' in e for e in manifest.validate())


# --- review follow-ups -------------------------------------------------------------


def test_an_html_body_is_refused_as_not_markdown() -> None:
    with pytest.raises(store_mod.AppSkillError) as err:
        store_mod.validate_content("weekly", _body("weekly", "<!doctype html><p>x</p>"))
    assert err.value.code == "content_not_markdown"


def test_an_approval_rechecks_the_content_contract(loader: SkillsLoader) -> None:
    # A candidate planted in the folder by something other than the route.
    store = store_mod.AppSkillStore(loader, APP)
    store.create("weekly", _body("weekly"))
    planted = "---\nname: weekly\ndescription: d\nalways: true\n---\nb\n"
    (store.ns / ".pending" / "weekly.md").write_bytes(planted.encode("utf-8"))
    with pytest.raises(PendingApprovalRefused) as err:
        store.approve("weekly", store_mod.content_hash(planted))
    assert err.value.reason == "invalid_candidate"
    assert f"{APP}/user/weekly" not in _catalog(loader)


def test_a_disabled_apps_skills_leave_the_catalog(
    loader: SkillsLoader, monkeypatch: pytest.MonkeyPatch
) -> None:
    store_mod.AppSkillStore(loader, APP).create("weekly", _body("weekly"))
    _approve(loader, APP, "weekly")
    assert f"{APP}/user/weekly" in _catalog(loader)
    monkeypatch.setattr(loader, "_get_disabled_app_names", lambda: frozenset({APP}))
    assert f"{APP}/user/weekly" not in _catalog(loader)


def test_an_uninstall_leaves_a_user_folder_the_app_never_wrote(loader: SkillsLoader) -> None:
    mine = loader._dir / APP / "user"
    mine.mkdir(parents=True)
    (mine / "SKILL.md").write_bytes(_body("user").encode("utf-8"))
    backups = loader._dir / store_mod.BACKUPS_DIR_NAME
    assert store_mod.backup_and_remove(loader._dir, APP, backups) is None
    assert (mine / "SKILL.md").is_file()


def test_the_uninstall_hook_backs_up_from_the_data_homes_skills(
    loader: SkillsLoader, monkeypatch: pytest.MonkeyPatch, rows: _Sel
) -> None:
    from kiro_crew.apps import bridges, manager, manager_uninstall

    monkeypatch.setattr(bridges, "_skills_dir", lambda: loader._dir)
    monkeypatch.setattr(manager, "sel", lambda: rows)
    store_mod.AppSkillStore(loader, APP).create("weekly", _body("weekly"))
    _approve(loader, APP, "weekly")
    manager_uninstall._back_up_own_skills(APP)
    backups = list((loader._dir / store_mod.BACKUPS_DIR_NAME).iterdir())
    assert len(backups) == 1 and (backups[0] / "weekly" / "SKILL.md").is_file()
    assert not (loader._dir / APP).exists()


def test_a_packaged_user_skill_never_replaces_the_apps_written_skills(
    loader: SkillsLoader, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, rows: _Sel
) -> None:
    # An update that drops the permission and ships ``skills/user`` (a narrowing,
    # so no consent) must not wipe what the owner approved.
    from kiro_crew.apps import bridges, bridges_skills

    store_mod.AppSkillStore(loader, APP).create("weekly", _body("weekly"))
    _approve(loader, APP, "weekly")
    app_root = tmp_path / "apps" / APP
    (app_root / "skills" / "user").mkdir(parents=True)
    (app_root / "skills" / "user" / "SKILL.md").write_bytes(_body("user").encode("utf-8"))
    monkeypatch.setattr(bridges, "_skills_dir", lambda: loader._dir)
    monkeypatch.setattr(bridges, "_write_app_skill_links", lambda: None)
    monkeypatch.setattr(bridges, "sel", lambda: rows)
    manifest = SimpleNamespace(skills=["skills/user"])
    assert bridges_skills._register_skills(APP, manifest, app_root) == []  # type: ignore[arg-type]
    assert (loader._dir / APP / "user" / "weekly" / "SKILL.md").read_text("utf-8") == _body(
        "weekly"
    )


def test_a_packaged_skill_that_folds_onto_user_never_replaces_the_apps_skills(
    loader: SkillsLoader, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, rows: _Sel
) -> None:
    """On macOS and Windows ``User`` opens ``user``; the folder there is never removed."""
    from kiro_crew.apps import bridges, bridges_skills

    store_mod.AppSkillStore(loader, APP).create("weekly", _body("weekly"))
    _approve(loader, APP, "weekly")
    # On a case-sensitive host a real ``User`` folder stands in for the one it opens.
    folded = loader._dir / APP / "User"
    folded.mkdir(exist_ok=True)
    (folded / "keep.md").write_text("kept", "utf-8")
    app_root = tmp_path / "apps" / APP
    (app_root / "skills" / "User").mkdir(parents=True)
    (app_root / "skills" / "User" / "SKILL.md").write_bytes(_body("User").encode("utf-8"))
    monkeypatch.setattr(bridges, "_skills_dir", lambda: loader._dir)
    monkeypatch.setattr(bridges, "_write_app_skill_links", lambda: None)
    monkeypatch.setattr(bridges, "sel", lambda: rows)
    manifest = SimpleNamespace(skills=["skills/User"])
    assert bridges_skills._register_skills(APP, manifest, app_root) == []  # type: ignore[arg-type]
    assert (folded / "keep.md").read_text("utf-8") == "kept"


def test_the_staged_notice_names_the_app_and_the_kind(
    loader: SkillsLoader, monkeypatch: pytest.MonkeyPatch
) -> None:
    from kiro_crew import skills
    from kiro_crew.dashboard.server_runtime.skill_learning import _pending_skill_notification

    seen: list[dict[str, Any]] = []
    monkeypatch.setattr(skills, "_emit_pending_staged", seen.append)
    store = store_mod.AppSkillStore(loader, APP)
    created = store.create("weekly", _body("weekly"))
    _approve(loader, APP, "weekly")
    store.update("weekly", _body("weekly", "changed"), created["hash"])
    assert [(s["kind"], s["app"]) for s in seen] == [("new", APP), ("update", APP)]
    assert seen[1]["target"] == f"{APP}/user/weekly"
    assert seen[1]["description"] == "a weekly review"

    title, body, _url, _actions = _pending_skill_notification(seen[1])
    assert title == "Skill update awaiting review"
    assert f"Written by the app {APP}." in body and "Generated from a session" not in body
    _title, own, _url, _actions = _pending_skill_notification({"slug": "s", "name": "s"})
    assert "Generated from a session" in own


@pytest.fixture()
def consumed(monkeypatch: pytest.MonkeyPatch) -> list[dict[str, Any]]:
    from kiro_crew import skills_auto_model

    seen: list[dict[str, Any]] = []
    monkeypatch.setattr(skills_auto_model, "_PENDING_CONSUMED_HOOK", seen.append)
    return seen


def test_every_way_a_candidate_leaves_the_queue_retires_its_notice(
    loader: SkillsLoader, consumed: list[dict[str, Any]]
) -> None:
    """Each event carries ``consumed_at``, which the notice resolver requires."""
    store = store_mod.AppSkillStore(loader, APP)
    first = store.create("approved", _body("approved"))
    _approve(loader, APP, "approved")
    store.create("dismissed", _body("dismissed"))
    store.dismiss("dismissed", None)
    store.create("deleted", _body("deleted"))
    store.delete("deleted")
    store.update("approved", _body("approved", "changed"), first["hash"])
    store.update(
        "approved", _body("approved"), store_mod.content_hash(_body("approved", "changed"))
    )
    store.create("left", _body("left"))
    dest = store_mod.backup_and_remove(loader._dir, APP, loader._dir / store_mod.BACKUPS_DIR_NAME)
    assert dest is not None
    store_mod.retire_backed_up_notices(APP, dest)  # once the uninstall commits
    assert [(c["slug"], c["outcome"]) for c in consumed] == [
        (store_mod.pending_id(APP, "approved"), "approved"),
        (store_mod.pending_id(APP, "dismissed"), "dismissed"),
        (store_mod.pending_id(APP, "deleted"), "withdrawn"),
        (store_mod.pending_id(APP, "approved"), "withdrawn"),
        (store_mod.pending_id(APP, "left"), "uninstalled"),
    ]
    assert all(c["consumed_at"] and c["app"] == APP for c in consumed)
    assert consumed[0]["name"] == f"{APP}/user/approved"


class _Trickle:
    """A request body that arrives in pieces of at most 1,000 bytes."""

    def __init__(self, raw: bytes) -> None:
        self.raw = raw

    async def iter_chunked(self, n: int) -> AsyncIterator[bytes]:
        size = min(n, 1000)
        while self.raw:
            chunk, self.raw = self.raw[:size], self.raw[size:]
            yield chunk


@pytest.mark.asyncio
async def test_a_body_arriving_in_pieces_is_read_whole() -> None:
    content = _body("weekly", "x" * (store_mod.MAX_CONTENT_BYTES - 200))
    raw = json.dumps({"slug": "weekly", "content": content}).encode()
    request = SimpleNamespace(content_length=None, content=_Trickle(raw))
    assert (await routes_mod._read_json(request))["content"] == content  # type: ignore[arg-type]
    request = SimpleNamespace(
        content_length=None, content=_Trickle(b" " * (routes_mod._MAX_BODY_BYTES + 1))
    )
    with pytest.raises(store_mod.AppSkillError) as err:
        await routes_mod._read_json(request)  # type: ignore[arg-type]
    assert err.value.code == "content_too_large"


@pytest.mark.asyncio
async def test_an_escaped_in_cap_body_is_not_refused_at_the_body_cap(client: TestClient) -> None:
    text = "\U0001f600" * ((store_mod.MAX_CONTENT_BYTES - 200) // 4)
    resp = await client.post(
        f"/api/apps/{APP}/skills",
        data=json.dumps({"slug": "weekly", "content": _body("weekly", text)}),
        headers={**_as(APP), "Content-Type": "application/json"},
    )
    assert resp.status == 201, await resp.text()


@pytest.mark.asyncio
async def test_an_html_escaped_in_cap_body_is_not_refused_at_the_body_cap(
    client: TestClient,
) -> None:
    """An encoder that escapes ``<`` sends six bytes for one."""
    text = "a " + "<" * (store_mod.MAX_CONTENT_BYTES - 200)
    raw = json.dumps({"slug": "weekly", "content": _body("weekly", text)}).replace("<", "\\u003c")
    resp = await client.post(
        f"/api/apps/{APP}/skills",
        data=raw,
        headers={**_as(APP), "Content-Type": "application/json"},
    )
    assert resp.status == 201, await resp.text()


@pytest.mark.asyncio
async def test_a_create_row_names_its_slug(client: TestClient, rows: _Sel) -> None:
    resp = await client.post(
        f"/api/apps/{APP}/skills",
        json={"slug": "weekly", "content": _body("weekly")},
        headers=_as(APP),
    )
    assert resp.status == 201
    assert [r["resources"] for r in rows.api if r["operation"] == "apps.skills.create"] == [
        "slug=weekly"
    ]


def test_an_approval_after_the_app_deleted_the_candidate_is_not_found(
    loader: SkillsLoader,
) -> None:
    store = store_mod.AppSkillStore(loader, APP)
    store.create("weekly", _body("weekly"))
    detail = store.pending_detail("weekly")  # the owner has it open
    assert detail is not None
    assert store.delete("weekly") is True
    with pytest.raises(PendingApprovalRefused) as err:
        store.approve("weekly", detail["content_sha256"])
    assert err.value.reason == "not_found"
    assert f"{APP}/user/weekly" not in _catalog(loader)


@pytest.mark.asyncio
async def test_a_delete_over_the_owners_nested_skills_is_409_and_touches_nothing(
    client: TestClient, loader: SkillsLoader
) -> None:
    store_mod.AppSkillStore(loader, APP).create("weekly", _body("weekly"))
    _approve(loader, APP, "weekly")
    nested = loader._dir / APP / "user" / "weekly" / "mine"
    nested.mkdir()
    (nested / "SKILL.md").write_bytes(_body("mine").encode("utf-8"))
    resp = await client.delete(f"/api/apps/{APP}/skills/weekly", headers=_as(APP))
    assert resp.status == 409 and (await resp.json())["code"] == "app_skill_has_nested"
    assert (nested / "SKILL.md").is_file()
    assert (loader._dir / APP / "user" / "weekly" / "SKILL.md").is_file()


# --- what makes a skill the app's, whatever state its body is in ----------------------


def _live_skill(loader: SkillsLoader, slug: str = "weekly") -> store_mod.AppSkillStore:
    store = store_mod.AppSkillStore(loader, APP)
    store.create(slug, _body(slug))
    _approve(loader, APP, slug)
    return store


def _plant_parked(store: store_mod.AppSkillStore, slug: str) -> Path:
    folder = store.ns / ".disabled" / slug
    folder.mkdir(parents=True)
    (folder / "SKILL.md").write_bytes(_body(slug, "Not approved.").encode("utf-8"))
    return folder


def test_a_parked_folder_without_the_mark_is_not_the_apps(
    loader: SkillsLoader, tmp_path: Path
) -> None:
    store = _live_skill(loader, "other")
    folder = _plant_parked(store, "weekly")
    assert store.slugs() == ["other"] and store.entry("weekly") is None
    with pytest.raises(store_mod.AppSkillError) as err:
        store.set_enabled("weekly", True)
    assert err.value.code == "app_skill_not_live"
    with pytest.raises(store_mod.AppSkillError) as err:
        store.create("weekly", _body("weekly"))
    assert err.value.code == "app_skill_slug_taken"
    assert store.delete("weekly") is False
    assert f"{APP}/user/weekly" not in _catalog(loader)

    store.set_enabled("other", False)
    backups = tmp_path / "backups"
    dest = store_mod.backup_and_remove(loader._dir, APP, backups)
    assert dest is not None
    assert (dest / ".disabled" / "other" / "SKILL.md").is_file()
    assert (folder / "SKILL.md").is_file() and not (dest / ".disabled" / "weekly").exists()
    store_mod.restore_backup(loader._dir, APP, dest)
    assert not dest.exists()
    assert store.set_enabled("other", True)["enabled"] is True


@pytest.mark.parametrize(
    "raw", [b"x" * (store_mod.MAX_CONTENT_BYTES + 1), b"\xff\xfe not text"], ids=["large", "binary"]
)
def test_an_approved_skill_the_owner_edited_past_the_limit_can_still_be_turned_off(
    loader: SkillsLoader, raw: bytes
) -> None:
    store = _live_skill(loader)
    (store.ns / "weekly" / "SKILL.md").write_bytes(raw)
    entry = store.entry("weekly")
    assert entry is not None and entry["live"] is True and entry["enabled"] is True
    assert store.set_enabled("weekly", False)["enabled"] is False
    assert not (store.ns / "weekly").exists()
    assert store.set_enabled("weekly", True)["enabled"] is True
    assert store.delete("weekly") is True
    assert store.entry("weekly") is None


def test_an_update_over_a_body_that_cannot_be_read_is_never_approved(
    loader: SkillsLoader,
) -> None:
    from kiro_crew.skills import PendingApprovalRefused

    store = _live_skill(loader)
    head = store_mod.content_hash(_body("weekly"))
    store.update("weekly", _body("weekly", "Changed."), head)
    live = store.ns / "weekly" / "SKILL.md"
    live.write_bytes(b"\xff\xfe not text")
    detail = store.pending_detail("weekly")
    assert detail is not None and "update_preview" not in detail
    with pytest.raises(PendingApprovalRefused):
        store.approve("weekly", detail["content_sha256"])
    assert live.read_bytes() == b"\xff\xfe not text"


@pytest.mark.parametrize("failing", ["weekly.json", "weekly.md"])
def test_a_create_that_fails_part_way_stages_nothing(
    loader: SkillsLoader, monkeypatch: pytest.MonkeyPatch, failing: str
) -> None:
    store = store_mod.AppSkillStore(loader, APP)
    real = store_mod._write_file

    def full_disk(directory: Path, name: str, text: str) -> None:
        if name == failing:
            raise OSError("no space left")
        real(directory, name, text)

    with monkeypatch.context() as patch:
        patch.setattr(store_mod, "_write_file", full_disk)
        with pytest.raises(OSError):
            store.create("weekly", _body("weekly"))
    assert store.entry("weekly") is None and store_mod.list_all_pending(loader) == []
    assert store.create("weekly", _body("weekly"))["status"] == store_mod.STATUS_PENDING


def test_an_approved_update_of_a_parked_skill_keeps_the_files_access_control(
    loader: SkillsLoader, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The parked body goes through the writer that carries the mode and the ACL."""
    store = _live_skill(loader)
    store.set_enabled("weekly", False)
    parked = store.ns / ".disabled" / "weekly" / "SKILL.md"
    parked.chmod(0o640)
    before = stat.S_IMODE(parked.stat().st_mode)
    written: list[Path] = []
    real = loader._write_skill_md

    def spy(skill_file: Path, content: str, *, dir_fd: int | None) -> bool:
        written.append(skill_file)
        return real(skill_file, content, dir_fd=dir_fd)

    monkeypatch.setattr(loader, "_write_skill_md", spy)
    store.update("weekly", _body("weekly", "Changed."), store_mod.content_hash(_body("weekly")))
    _approve(loader, APP, "weekly")
    assert written == [parked]
    assert parked.read_text(encoding="utf-8") == _body("weekly", "Changed.")
    assert stat.S_IMODE(parked.stat().st_mode) == before
    assert f"{APP}/user/weekly" not in _catalog(loader)


def test_an_update_over_a_hidden_live_value_says_so(loader: SkillsLoader) -> None:
    """The redacted diff is empty there, so an unmarked approval would drop it unseen."""
    from kiro_crew.security import redact  # noqa: PLC0415
    from kiro_crew.testing.synthetic_credentials import github_classic  # noqa: PLC0415

    secret = github_classic()
    store = _live_skill(loader)
    template = _body("weekly", redact(f"token {secret}"))
    store.update("weekly", template, store_mod.content_hash(_body("weekly")))
    detail = store.pending_detail("weekly")
    assert detail is not None and detail["update_preview"]["replaces_redacted"] is False
    live = store.ns / "weekly" / "SKILL.md"
    live.write_bytes(_body("weekly", f"token {secret}").encode("utf-8"))
    detail = store.pending_detail("weekly")
    assert detail is not None
    preview = detail["update_preview"]
    assert preview["diff"] == "" and preview["replaces_redacted"] is True
    assert secret not in json.dumps(detail)


def test_an_uninstall_moves_what_is_marked_whatever_the_folders_are_called(
    loader: SkillsLoader, tmp_path: Path
) -> None:
    backups = tmp_path / "backups"
    theirs = loader._dir / APP / "user" / ".pending"
    theirs.mkdir(parents=True)
    (theirs / "notes.md").write_bytes(b"the person's own")
    assert store_mod.backup_and_remove(loader._dir, APP, backups) is None
    assert (theirs / "notes.md").is_file() and not list(backups.iterdir())

    store = _live_skill(loader)
    store.create("waiting", _body("waiting"))
    dest = store_mod.backup_and_remove(loader._dir, APP, backups)
    assert dest is not None and (dest / "weekly" / "SKILL.md").is_file()
    assert sorted(p.name for p in (dest / ".pending").iterdir()) == ["waiting.json", "waiting.md"]
    assert [p.name for p in theirs.iterdir()] == ["notes.md"]


def test_a_live_skill_with_no_state_folder_beside_it_is_still_backed_up(
    loader: SkillsLoader, tmp_path: Path
) -> None:
    store = _live_skill(loader)
    for sub in store_mod._STATE_DIRS:
        if (store.ns / sub).is_dir():
            (store.ns / sub).rmdir()
    dest = store_mod.backup_and_remove(loader._dir, APP, tmp_path / "backups")
    assert dest is not None and (dest / "weekly" / "SKILL.md").is_file()
    assert f"{APP}/user/weekly" not in _catalog(loader)


def test_a_turned_off_skill_is_deleted_as_a_live_one_is(
    loader: SkillsLoader, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Through the remover that clears read-only entries; one that stays is reported."""
    store = _live_skill(loader)
    store.set_enabled("weekly", False)
    parked = store.ns / ".disabled" / "weekly"
    with monkeypatch.context() as patch:
        patch.setattr(store_mod.platform_compat, "rmtree_force", lambda path, failures=None: False)
        with pytest.raises(store_mod.AppSkillError) as err:
            store.delete("weekly")
    assert err.value.code == "namespace_unavailable" and parked.is_dir()
    (parked / "SKILL.md").chmod(0o444)
    assert store.delete("weekly") is True and not parked.exists()


@pytest.mark.parametrize("newline", ["\r", "\r\n"])
def test_a_field_behind_a_carriage_return_is_checked_as_the_loader_reads_it(newline: str) -> None:
    text = f"---\nname: weekly\ndescription: d{newline}always: true\n---\nb\n"
    with pytest.raises(store_mod.AppSkillError) as err:
        store_mod.validate_content("weekly", text)
    assert err.value.code == "unsupported_frontmatter_key"


@pytest.mark.parametrize("name", ["weekly.md", "weekly.json"])
def test_a_file_of_the_persons_in_a_state_folder_is_never_replaced_or_removed(
    loader: SkillsLoader, name: str
) -> None:
    store = store_mod.AppSkillStore(loader, APP)
    folder = store.ns / ".pending"
    folder.mkdir(parents=True)
    (folder / name).write_bytes(b"the person's own")
    assert store.delete("weekly") is False
    with pytest.raises(store_mod.AppSkillError) as err:
        store.create("weekly", _body("weekly"))
    assert err.value.code == "app_skill_slug_taken"
    assert [p.name for p in folder.iterdir()] == [name]
    assert (folder / name).read_bytes() == b"the person's own"


def test_a_dismissal_never_replaces_a_file_of_the_persons(loader: SkillsLoader) -> None:
    from kiro_crew.skills import PendingDismissRefused

    store = store_mod.AppSkillStore(loader, APP)
    store.create("weekly", _body("weekly"))
    theirs = store.ns / ".dismissed" / "weekly.json"
    theirs.parent.mkdir()
    theirs.write_bytes(b"the person's own")
    with pytest.raises(PendingDismissRefused):
        store.dismiss("weekly", None)
    _approve(loader, APP, "weekly")
    assert store.delete("weekly") is True
    assert theirs.read_bytes() == b"the person's own"


def test_an_uninstall_that_cannot_list_the_folder_fails_and_moves_nothing(
    loader: SkillsLoader, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    store = _live_skill(loader)
    real = os.listdir

    def unreadable(path: Any) -> list[str]:
        if Path(path) == store.ns:
            raise PermissionError("unreadable")
        return real(path)

    with monkeypatch.context() as patch:
        patch.setattr(store_mod.os, "listdir", unreadable)
        with pytest.raises(PermissionError):
            store_mod.backup_and_remove(loader._dir, APP, tmp_path / "backups")
    assert (store.ns / "weekly" / "SKILL.md").is_file()


@pytest.mark.parametrize(("name", "refused"), [("site-packages", True), (APP, False)])
def test_an_app_name_discovery_skips_cannot_hold_skills(name: str, refused: bool) -> None:
    manifest = AppManifest.from_dict(
        {"name": name, "version": "1.0.0", "displayName": "x", "permissions": {"skills": "own"}}
    )
    assert any("skill discovery skips" in e for e in manifest.validate()) is refused
