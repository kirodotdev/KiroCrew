"""Homes, Bots and archives for the instance export and import round trip.

``test_portability_bots_round_trip.py`` builds real Bots on one data home and Kiro
home, exports them through ``create_export_zip`` and imports the archive into another
pair with ``apply_import_zip``. :func:`homes_fixture` is the one fixture here: a test
module imports it by that name and its tests request ``homes``.

* :class:`Homes` switches the data home (``KIROCREW_HOME``) and the Kiro home
  (``KIRO_HOME``) between named pairs under ``tmp_path``, so each side of a round trip
  has its own config, stores, transcripts and crewmate files.
* :func:`create_bot` creates a Bot the way ``kirocrew agent create`` does: a private
  version-2 memory store, its own workspace, one locked config write, then the minimal
  crewmate file. :func:`boot_first_crewmate` makes the first crewmate ``mate`` the way a
  gateway's boot does, its crewmate file included.
* :func:`apply_dashboard` saves a dashboard package to the real artifact store and
  puts it in force with ``instance.apply_package``.
* :func:`members_app` serves the thread and dashboard routes with the standalone owner
  as the caller; :func:`open_thread`, :func:`get_dashboard` and :func:`chat_in_dm` call
  them on the current home.
* :func:`rewrite_archive` copies an archive member by member in Python, so a hostile
  variant is data the test builds, never a command line.
"""

from __future__ import annotations

import asyncio
import errno
import io
import json
import os
import zipfile
from collections.abc import Callable, Mapping
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from real_data_home import refuse_real_home

from kiro_crew import mate_config, owner_only_files, platform_compat
from kiro_crew.artifact_store import dashboard_package as dp
from kiro_crew.artifacts import ArtifactStore
from kiro_crew.config.loader import KiroCrewAgentConfig, KiroCrewConfig, _invalidate_config_cache
from kiro_crew.config.paths import data_home
from kiro_crew.dashboard_templates import catalog, instance
from kiro_crew.portability_bot_types import ImportedBot
from kiro_crew.testing.wait import async_wait_until

#: The top directory of an archive this module writes from nothing.
ARCHIVE_PREFIX = "kirocrew-export"
#: The template a Bot adopts before its package is applied.
TEMPLATE_ID = "fixture-board"
TEMPLATE_PAGE = '<div><b data-dashboard-field="credits"></b></div>'


def install_fixture_catalog(root: Path, mp: pytest.MonkeyPatch) -> None:
    """One built-in template these tests own, so ``instance.adopt`` has something to adopt."""
    manifest = {
        "id": TEMPLATE_ID,
        "version": 1,
        "title": "Fixture board",
        "description": "A template these tests own.",
        "source": "builtin",
        "fields": {"credits": {"type": "number", "source": {"fold": "usage", "path": "credits"}}},
    }
    builtin = root / "builtin" / TEMPLATE_ID
    builtin.mkdir(parents=True)
    (builtin / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    (builtin / "template.html").write_text(TEMPLATE_PAGE, encoding="utf-8")
    mp.setattr(catalog, "builtin_dir", lambda: builtin.parent)


#: Where a new Bot file cannot be published: a Windows volume without hard links, while
#: another program holds each new file (every Bot file is published by a rename there); a
#: POSIX filesystem with neither hard links
#: nor an atomic no-replace rename; a mount without hard links that keeps a file readable
#: by others.
NO_PUBLISH = ("windows_no_links", "no_links_no_rename", "mount_keeps_readable")


def without_a_publish(
    mp: pytest.MonkeyPatch, case: str, only: Callable[[str], bool] = lambda _dest: True
) -> None:
    """Make :data:`NO_PUBLISH` *case* hold for every destination path *only* accepts."""
    link, rename, move = os.link, platform_compat.rename_noreplace, os.rename

    def no_link(src: Any, dst: Any, **kwargs: Any) -> None:
        if only(os.fspath(dst)):
            raise OSError(errno.EPERM, "Operation not permitted")
        link(src, dst, **kwargs)

    def no_rename(src: Any, dst: Any, **kwargs: Any) -> None:
        if ".publish-" in os.fspath(src) or os.fspath(src).endswith(".tmp"):
            raise NotImplementedError("atomic no-replace rename is unavailable")
        rename(src, dst, **kwargs)

    def held(src: Any, dst: Any, **kwargs: Any) -> None:
        if only(os.fspath(dst)):
            raise PermissionError(errno.EACCES, "Access is denied")
        move(src, dst, **kwargs)

    def readable(_path: Path) -> None:
        raise PermissionError(errno.EPERM, "the mount keeps the file readable by others")

    class OnWindows:
        """``platform_compat`` as the publishing modules see it on Windows."""

        IS_POSIX, IS_WINDOWS = False, True

        def __getattr__(self, name: str) -> Any:
            return getattr(platform_compat, name)

    mp.setattr(os, "link", no_link)
    if case == "windows_no_links":
        for module in (owner_only_files, mate_config):
            mp.setattr(module, "platform_compat", OnWindows())
        mp.setattr(os, "rename", held)
    elif case == "no_links_no_rename":
        mp.setattr(platform_compat, "rename_noreplace", no_rename)
    else:
        mp.setattr(owner_only_files, "_require_owner_only", readable)


def windows_volume_without_hard_links(mp: pytest.MonkeyPatch) -> None:
    """A Windows volume that refuses a link and whose ``os.rename`` refuses a taken name."""
    without_a_publish(mp, "windows_no_links", only=lambda _dest: False)
    move = os.rename

    def no_link(_src: Any, _dst: Any, **_kwargs: Any) -> None:
        raise OSError(errno.EPERM, "Operation not permitted")

    def rename(src: Any, dst: Any, **kwargs: Any) -> None:
        if os.path.lexists(dst):
            raise FileExistsError(errno.EEXIST, "Cannot create a file when it already exists")
        move(src, dst, **kwargs)

    mp.setattr(os, "link", no_link)
    mp.setattr(os, "rename", rename)


class Homes:
    """Named data-home and Kiro-home pairs under one root; :meth:`use` switches to one."""

    def __init__(self, root: Path, mp: pytest.MonkeyPatch) -> None:
        self.root = root
        self.mp = mp
        self.current = ""

    def use(self, name: str) -> Path:
        """Point ``KIROCREW_HOME`` and ``KIRO_HOME`` at pair *name*; return its data home."""
        kiro = self.root / name / "kiro"
        (kiro / "agents").mkdir(parents=True, exist_ok=True)
        self.mp.setenv("KIROCREW_HOME", str(self.root / name / "crew"))
        self.mp.setenv("KIRO_HOME", str(kiro))
        _invalidate_config_cache()
        self.current = name
        return data_home()

    def kiro(self, name: str) -> Path:
        return self.root / name / "kiro"


@pytest.fixture(name="homes")
def homes_fixture(tmp_path: Path, _floor_monkeypatch: pytest.MonkeyPatch) -> Homes:
    """Named data homes under the test's folder, and the fixture template to adopt."""
    install_fixture_catalog(tmp_path / "catalog", _floor_monkeypatch)
    return Homes(tmp_path / "homes", _floor_monkeypatch)


@dataclass(frozen=True)
class MadeBot:
    """A Bot :func:`create_bot` made, with what its derived DM thread is keyed by."""

    name: str
    slug: str
    member_id: str
    store: str
    workspace: str

    @property
    def slot_key(self) -> str:
        from kiro_crew.members import member_slot_key

        return member_slot_key(self.slug, self.store)

    @property
    def history_key(self) -> str:
        from kiro_crew.members import member_thread_session_alias

        return member_thread_session_alias(self.slug, self.store)


def imported_bot(name: str, **fields: str) -> ImportedBot:
    """Version-2 Bot *name* as the roster step hands it to the others; *fields* override."""
    slug = fields.get("slug", name.lower())
    store = fields.get("memory_store", f"{slug}-store")
    slot = f"member-{slug}.memory-{store}"
    return replace(ImportedBot(name, slug, slug, store, store, slot, name), **fields)


def version_1_bot(name: str, slug: str) -> ImportedBot:
    """Version-1 Bot *name*: no ``member_id``, and the default memory store."""
    return ImportedBot(name, slug, "", "default", "", f"member-{slug}", name)


def create_bot(name: str, *, crewmate_file: bool = True) -> MadeBot:
    """Create Bot *name* on the current home as ``kirocrew agent create`` does."""
    from kiro_crew import mate_config
    from kiro_crew.config.paths import mate_agents_dir
    from kiro_crew.member_workspace import AUTO_WORKSPACE, provision_member_workspace
    from kiro_crew.members import member_slug
    from kiro_crew.memory_stores import persist_member_config, provision_member_memory

    # This saves the config and, with crewmate_file, writes the Bot's crewmate file.
    refuse_real_home()
    refuse_real_home(mate_agents_dir())
    cfg = KiroCrewConfig.load()
    cfg.agents[name] = KiroCrewAgentConfig(kiro_agent=name, workspace=AUTO_WORKSPACE)
    provision_member_memory(cfg, name)
    workspace = provision_member_workspace(cfg, name)
    persist_member_config(cfg, name, create=True, new_workspace=workspace)
    if crewmate_file:
        mate_config.write_mate_config(name)
    cfg = KiroCrewConfig.load()
    agent = cfg.agents[name]
    return MadeBot(
        name=name,
        slug=member_slug(name, cfg),
        member_id=agent.member_id,
        store=agent.memory_store,
        workspace=agent.workspace,
    )


#: A worker base the boot migration reads (``mate_config_migration._worker_base``); the
#: real one is generated at gateway boot, which these tests do not run.
WORKER_BASE = {
    "name": "kirocrew-mate-worker",
    "prompt": "You do the work you are given.",
    "mcpServers": {},
    "tools": ["fs_read"],
    "allowedTools": ["fs_read"],
}


def boot_first_crewmate() -> MadeBot:
    """Boot the current home the way a gateway does for its first crewmate ``mate``.

    ``create_first_crewmate_once`` (the config entry, its private store and workspace,
    the owed welcome), then the boot migration ``migrate_existing_crewmates``, which
    moves it onto its own crewmate file seeded from the default template, against
    :data:`WORKER_BASE`. Returns it as a :class:`MadeBot`.
    """
    from kiro_crew.agent_files import ASSISTANT_MEMBER_NAME, MATE_WORKER_AGENT_FILENAME
    from kiro_crew.agent_materialization.first_crewmate import create_first_crewmate_once
    from kiro_crew.config.paths import mate_agents_dir
    from kiro_crew.mate_config_migration import migrate_existing_crewmates
    from kiro_crew.members import member_slug

    # The boot below saves the config and writes crewmate files.
    refuse_real_home()
    mates = mate_agents_dir()
    refuse_real_home(mates)
    mates.mkdir(parents=True, exist_ok=True)
    (mates / MATE_WORKER_AGENT_FILENAME).write_text(json.dumps(WORKER_BASE), encoding="utf-8")
    create_first_crewmate_once()
    _invalidate_config_cache()
    report = migrate_existing_crewmates()
    assert report.migrated == [ASSISTANT_MEMBER_NAME], report
    _invalidate_config_cache()
    cfg = KiroCrewConfig.load()
    agent = cfg.agents[ASSISTANT_MEMBER_NAME]
    assert agent.kiro_agent == ASSISTANT_MEMBER_NAME, agent
    return MadeBot(
        name=ASSISTANT_MEMBER_NAME,
        slug=member_slug(ASSISTANT_MEMBER_NAME, cfg),
        member_id=agent.member_id,
        store=agent.memory_store,
        workspace=agent.workspace,
    )


def dashboard_package(slug: str, html: str) -> dict[str, Any]:
    """A valid dashboard package bound to the Bot of *slug*, showing *html*."""
    return dict(
        dp.validate_package(
            {
                "kind": "dashboard",
                "bound_to": f"crewmate:{slug}",
                "model": {
                    "types": {
                        "goal": {
                            "type": "text",
                            "label": "Goal",
                            "source": {"fold": "work", "path": "conductor.goal"},
                        }
                    }
                },
                "view": {"html": html},
                "theme": {"tokens": {}},
            }
        )
    )


@dataclass(frozen=True)
class AppliedDashboard:
    package: str
    version: int
    digest: str
    html: str


def save_package(name: str, package: Mapping[str, Any]) -> str:
    """Save dashboard *package* as a new artifact of the current home; the artifact's slug."""
    return (
        ArtifactStore(data_home() / "artifacts")
        .create(
            name=name,
            content=dp.dump_package(package),
            kind=dp.DASHBOARD_KIND,
            source="dashboard",
        )
        .slug
    )


def rewrite_package(package: str, content: Mapping[str, Any]) -> None:
    """Save *content* over artifact *package*, under the token of the content it holds."""
    store = ArtifactStore(data_home() / "artifacts")
    token = store.get(package, assign_token=True).content_token
    store.update(package, content=dp.dump_package(content), expected_token=token)


def rebind(package: str, slug: str) -> None:
    """Rebind *package* to Bot *slug* the ordinary way: same layout, so no new version."""
    store = ArtifactStore(data_home() / "artifacts")
    before = store.get(package)
    html = dp._decode_package(before.content or "")["view"]["html"]
    rewrite_package(package, dashboard_package(slug, html))
    assert store.get(package).version == before.version


def put_in_force(slug: str, package: str) -> instance.Instance:
    """Apply the live version of artifact *package* to Bot *slug*; the new record."""
    loaded = ArtifactStore(data_home() / "artifacts").get(package)
    return instance.apply_package(
        slug,
        package_slug=package,
        package_version=int(loaded.version),
        content=dp.canonical_package_content(loaded.content or ""),
    )


def apply_dashboard(
    bot: MadeBot,
    html: str,
    refresh: list[dict[str, Any]] | None = None,
    summaries: list[dict[str, Any]] | None = None,
) -> AppliedDashboard:
    """Save a package for *bot* to the artifact store and put it in force."""
    package = dashboard_package(bot.slug, html)
    if refresh is not None:
        package = dp.validate_package({**package, "refresh": refresh})
    if summaries is not None:
        package = dp.validate_package({**package, "summaries": summaries})
    slug = save_package(f"{bot.slug} board", package)
    instance.adopt(bot.slug, TEMPLATE_ID)
    record = put_in_force(bot.slug, slug)
    return AppliedDashboard(slug, record.package_version, str(record.package_digest), html)


async def open_thread(slug: str) -> tuple[int, dict[str, Any], list[str]]:
    """POST the thread route on the current home: the status, the body, the slot's messages."""
    from chat_test_helpers import _make_state

    state = _make_state(data_home() / "sessions")
    async with TestClient(TestServer(members_app(state))) as client:
        resp = await client.post(f"/api/members/{slug}/thread")
        body = await resp.json()
    slot = state._slots.get(body.get("slot_key", "")) if isinstance(body, dict) else None
    messages = [str(m.get("content")) for m in (slot.messages if slot is not None else [])]
    return resp.status, body, messages


async def get_dashboard(bot: MadeBot) -> tuple[int, dict[str, Any]]:
    """GET the Bot's dashboard route on the current home: the status and the body."""
    from chat_test_helpers import _make_state

    state = _make_state(data_home() / "sessions")
    async with TestClient(TestServer(members_app(state))) as client:
        resp = await client.get(f"/api/members/{bot.slug}/dashboard", params={"member": bot.name})
        return resp.status, await resp.json()


async def chat_in_dm(bot: MadeBot, *lines: str) -> None:
    """Open the Bot's DM thread through the route, then write *lines* to its transcript.

    The open binds the thread to the Bot's private store, as a person's first open
    does; the lines stand in for the turns that followed.
    """
    from kiro_crew.history import ConversationLog

    status, body, _messages = await open_thread(bot.slug)
    assert status == 200, body
    assert body["slot_key"] == bot.slot_key, body
    log = ConversationLog(base_dir=data_home() / "sessions")
    for line in lines:
        await asyncio.to_thread(log.append, bot.history_key, "user", line)


def members_app(state: Any) -> web.Application:
    """The member thread and dashboard routes, called as the standalone-local owner."""
    from kiro_crew.dashboard.handlers.member_dashboard import register_member_dashboard_routes
    from kiro_crew.dashboard.handlers.members import api_member_thread

    @web.middleware
    async def _owner(request: web.Request, handler: Callable[..., Any]) -> web.StreamResponse:
        request["app"] = ""
        request["user"] = "local-app"
        response: web.StreamResponse = await handler(request)
        return response

    app = web.Application(middlewares=[_owner])
    app["state"] = state
    app.router.add_post("/api/members/{slug}/thread", api_member_thread)
    register_member_dashboard_routes(app)
    return app


def export_archive(path: Path, *, memory_only: bool = False) -> Path:
    """Export the current home, chats included, to *path*."""
    from kiro_crew.portability import create_export_zip

    data, _manifest = create_export_zip(include_sessions=True, memory_only=memory_only)
    path.write_bytes(data)
    return path


def archive_prefix(path: Path) -> str:
    """The one top directory every member of the archive at *path* sits under."""
    with zipfile.ZipFile(path) as zf:
        tops = {name.partition("/")[0] for name in zf.namelist()}
    assert len(tops) == 1, tops
    return tops.pop()


def archive_members(path: Path) -> dict[str, bytes]:
    """Every file member of the archive at *path*, by its name below the top directory."""
    out: dict[str, bytes] = {}
    with zipfile.ZipFile(path) as zf:
        for info in zf.infolist():
            if not info.is_dir():
                out[info.filename.partition("/")[2]] = zf.read(info)
    return out


def write_archive(
    path: Path, members: Mapping[str, bytes | str], prefix: str = ARCHIVE_PREFIX
) -> Path:
    """An archive at *path* holding *members* (names below the top directory *prefix*)."""
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        for rel, data in members.items():
            zf.writestr(f"{prefix}/{rel}", data)
    path.write_bytes(buf.getvalue())
    return path


def rewrite_archive(
    src: Path,
    dst: Path,
    *,
    drop: Callable[[str], bool] = lambda _rel: False,
    add: Mapping[str, bytes] | None = None,
    edit: Mapping[str, Callable[[Any], Any]] | None = None,
) -> Path:
    """Copy archive *src* to *dst*: drop members, add others, and edit JSON members.

    Each *edit* entry maps a member name to a function from its parsed JSON to the
    JSON written in its place (it may change the object it is given and return it).
    """
    members = {rel: data for rel, data in archive_members(src).items() if not drop(rel)}
    for rel, change in (edit or {}).items():
        members[rel] = json.dumps(change(json.loads(members[rel]))).encode()
    members.update(add or {})
    return write_archive(dst, members, archive_prefix(src))


async def remove_when_free(remove: Callable[[], None]) -> None:
    """Run *remove* off the loop, again while the host answers ``PermissionError``.

    The conversation log closes a transcript's lock sidecar off the event loop
    (``history_locks._schedule_flock_release``), so right after a chat or an export
    that file can still be open, and Windows refuses to delete an open file.
    """

    def attempt() -> bool:
        remove()
        return True

    await async_wait_until(attempt, ignoring=(PermissionError,), off_loop=True)


def tree_bytes(root: Path) -> dict[str, bytes | None]:
    """Every entry under *root*: file bytes, ``None`` for a directory; lock files left out."""
    if not root.exists():
        return {}
    return {
        p.relative_to(root).as_posix(): (p.read_bytes() if p.is_file() else None)
        for p in sorted(root.rglob("*"))
        if not p.name.endswith(".lock")
    }
