"""A failed read of an app's record never costs the owner their agent edits.

``installed.json`` can fail to read for a moment. The app is then refused and its agent
specs go, as after any refusal, but each is copied to ``<app>--<agent>.edits`` first and the
next registration takes the owner's edits from there. A copy ends with trust taken away and
with an uninstall, and serves only the install it was made for.
"""

from __future__ import annotations

import errno
import json
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
from aiohttp.test_utils import TestClient, TestServer
from apps_routes_coverage_helpers import APP, _make_app, _setup_env

import kiro_crew.apps as apps
import kiro_crew.apps.backend as backend
from kiro_crew.apps import (
    bridges,
    builtin_adoption,
    execution,
    manager,
    manager_builtins,
    manager_uninstall,
)
from kiro_crew.apps.manifest import AppManifest
from kiro_crew.apps.teardown import teardown_app_runtime
from kiro_crew.dashboard.handlers.security import api_trusted_app_revoke

REPOSITORY = "https://example.test/owner/app"
_EDITS = {"model": "my-own-model", "description": "mine", "welcomeMessage": "hi there"}


def _gateway_start() -> None:
    """The start's one pass over every app, then the start of each that is on."""
    backend.start_enabled_app_backends(backend.vet_enabled_apps())


ENTRIES: dict[str, Callable[[], Any]] = {
    "boot": _gateway_start,
    "register": lambda: bridges.register_app(APP),
    "refresh": lambda: bridges.refresh_app_agents(APP),
}
#: Also the start's own registration of one app. The start asks whether the app may run
#: right before it, so this step refuses none itself: "boot" is that check and this step.
REGISTRATIONS = {
    **ENTRIES,
    "reconcile": lambda: bridges.reconcile_enabled_app_resources(APP),
}


def _grant(home: Path, **agent: Any) -> None:
    (home / "config.json").write_text(json.dumps({"agent": agent}), encoding="utf-8")


def _trust(home: Path, repository: str = REPOSITORY) -> None:
    _grant(home, apps_trusted=[APP], apps_trusted_repositories={APP: repository})


def _tree(root: Path, *, agents: list[str]) -> Path:
    (root / "agents").mkdir(parents=True)
    manifest = {
        "name": APP,
        "version": "1.0.0",
        "displayName": "Record test app",
        "description": "App for record tests",
        "author": "tester",
        "agents": agents,
        "backend": {"entryPoint": "server.py"},
    }
    (root / "app.json").write_text(json.dumps(manifest), encoding="utf-8")
    (root / "server.py").write_text("", encoding="utf-8")
    (root / "agents" / "helper.json").write_text(
        json.dumps({"name": "helper", "model": "auto", "description": "v1", "tools": ["read"]}),
        encoding="utf-8",
    )
    return root


class _Installed:
    """The app installed, trusted, turned on and registered, with the owner's edits."""

    def __init__(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        self.home = _setup_env(tmp_path, monkeypatch)
        assert manager.install_app(_tree(tmp_path / "src" / APP, agents=["agents/helper.json"])).ok
        meta = manager._read_installed(APP)
        assert meta is not None
        meta.sourceUrl = REPOSITORY
        manager._write_installed(APP, meta)
        _trust(self.home)
        assert manager.enable_app(APP).ok
        assert bridges.register_app(APP).errors == []
        self.record = manager.app_dir(APP) / "installed.json"
        self.saved = self.record.read_bytes()
        self.agent = tmp_path / "kiro-agents" / f"{APP}--helper.json"
        config = {**json.loads(self.agent.read_text(encoding="utf-8")), **_EDITS}
        self.agent.write_text(json.dumps(config), encoding="utf-8")
        self.before = self.agent.read_bytes()
        self.copy = self.agent.with_suffix(".edits")
        self.started: list[str] = []
        monkeypatch.setattr(backend, "start_app_backend", self.started.append)
        monkeypatch.setattr(backend, "_reap_stale_app_backends", lambda: 0)

    def break_record(self) -> None:
        self.record.write_bytes(b"{")

    def copied(self) -> bool:
        """The owner's file is gone from its place, and whole in the copy."""
        if self.agent.exists() or not self.copy.exists():
            return False
        text = json.loads(self.copy.read_text(encoding="utf-8"))["spec"]
        return text.encode("utf-8", "surrogateescape") == self.before

    def gone(self) -> bool:
        return not self.agent.exists() and self.copies() == []

    def copies(self) -> list[str]:
        return sorted(path.name for path in self.agent.parent.glob("*.edits*"))

    def spec(self) -> dict[str, Any]:
        return json.loads(self.agent.read_text(encoding="utf-8"))

    def heal(self) -> None:
        self.record.write_bytes(self.saved)

    def edits(self) -> dict[str, Any]:
        config = self.spec()
        return {key: config.get(key) for key in _EDITS}


@pytest.fixture()
def app(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> _Installed:
    return _Installed(tmp_path, monkeypatch)


def _break_after(monkeypatch: pytest.MonkeyPatch, app: _Installed, entry: str) -> None:
    """Break the record right after *entry*'s own first read of it."""
    if entry == "boot":
        # The start's list of apps reads the record; everything later reads it again.
        real_list = backend.list_apps

        def _list(**kwargs: Any) -> list[dict[str, Any]]:
            rows = real_list(**kwargs)
            app.break_record()
            return rows

        monkeypatch.setattr(backend, "list_apps", _list)
        return
    first_read = "_registers_itself" if entry == "register" else "get_app"
    real_read = getattr(bridges, first_read)

    def _read(name: str, **kwargs: Any) -> Any:
        found = real_read(name, **kwargs)
        app.break_record()
        return found

    monkeypatch.setattr(bridges, first_read, _read)


@pytest.fixture()
def told(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """What the owner is told about copies."""
    bodies: list[str] = []
    monkeypatch.setattr(apps.agent_copies, "_tell_owner", lambda title, body: bodies.append(body))
    return bodies


def _refuse_unread(app: _Installed) -> None:
    app.break_record()
    bridges.register_app(APP)


def _rewrite_template(**values: Any) -> None:
    path = manager.app_dir(APP) / "agents" / "helper.json"
    template = {**json.loads(path.read_text(encoding="utf-8")), **values}
    path.write_text(json.dumps(template), encoding="utf-8")


def _install_again(app: _Installed, tmp_path: Path, repository: str = REPOSITORY) -> None:
    """What the owner does to get an app of this name running from *repository*."""
    _trust(app.home, repository)
    assert manager.install_app(tmp_path / "src" / APP, source_repository=repository).ok
    bridges.deregister_app(APP)  # the install leaves the app off, and the route does this
    assert manager.enable_app(APP).ok
    assert bridges.register_app(APP).errors == []


@pytest.mark.parametrize("entry", ENTRIES)
@pytest.mark.parametrize("when", ["from-the-start", "after-a-read", "one-read", "one-stat"])
def test_a_failed_read_copies_the_agent_file_and_the_next_start_restores_the_edits(
    app: _Installed, monkeypatch: pytest.MonkeyPatch, entry: str, when: str
) -> None:
    with monkeypatch.context() as patch:
        if when == "from-the-start":
            app.break_record()
        elif when == "after-a-read":
            _break_after(patch, app, entry)
        else:
            # Only the trust check's own read fails; the record reads before and after it.
            real, failed = manager.get_app, []

            def _fail_once(name: str, **kwargs: Any) -> dict[str, Any] | None:
                if failed:
                    return real(name, **kwargs)
                failed.append(name)
                if when == "one-stat":  # is_file() raises what is not a plain absence
                    raise OSError(errno.EIO, "stat failed")
                return None

            patch.setattr(manager, "get_app", _fail_once)
        ENTRIES[entry]()

    if entry == "boot" and when == "from-the-start":
        assert app.agent.read_bytes() == app.before  # a start lists only what reads
    else:
        assert app.copied()
    app.heal()
    app.started.clear()
    _gateway_start()

    assert app.started == [APP]
    assert app.edits() == _EDITS
    assert app.copies() == []


def test_a_restore_takes_only_what_the_owner_changed(app: _Installed) -> None:
    _refuse_unread(app)
    app.heal()
    _rewrite_template(description="v2", tools=["read", "write"], excludedTools=["shell"])

    assert bridges.register_app(APP).errors == []

    assert app.edits() == _EDITS
    assert app.spec()["excludedTools"] == ["shell"]
    assert "write" in app.spec()["tools"]
    # The values taken from the copy are the owner's from then on, as after any refresh.
    _rewrite_template(description="mine")
    bridges.register_app(APP)
    _rewrite_template(description="v3")
    bridges.register_app(APP)
    assert app.edits() == _EDITS


def _no_copy(monkeypatch: pytest.MonkeyPatch, *, no_rename: bool = False) -> None:
    def _full(path: Path, *args: Any, **kwargs: Any) -> None:
        raise OSError(errno.ENOSPC, "disk full", str(path))

    monkeypatch.setattr(apps.agent_copies, "atomic_write", _full)
    if no_rename:
        monkeypatch.setattr(apps.agent_copies, "replace_with_retry", _full)


@pytest.mark.parametrize("entry", ENTRIES)
@pytest.mark.parametrize("no_rename", [False, True], ids=["renamed", "lost"])
def test_a_file_that_cannot_be_copied_still_goes_and_the_owner_is_told(
    app: _Installed, monkeypatch: pytest.MonkeyPatch, told: list[str], entry: str, no_rename: bool
) -> None:
    kept = app.copy.with_name(app.copy.name + "-1")
    with monkeypatch.context() as patch:
        _break_after(patch, app, entry)
        _no_copy(patch, no_rename=no_rename)
        ENTRIES[entry]()

    assert not app.agent.exists()
    assert not app.agent.with_suffix(".template").exists()
    assert app.copies() == ([] if no_rename else [kept.name])
    if not no_rename:
        assert kept.read_bytes() == app.before
    assert len(told) == 1 and ("may be gone" if no_rename else str(kept)) in told[0]


def test_copying_lists_the_agents_folder_no_more_often_than_a_plain_removal(
    app: _Installed, monkeypatch: pytest.MonkeyPatch
) -> None:
    listings: list[Path] = []
    real = Path.iterdir

    def _iterdir(path: Path) -> Any:
        if path == app.agent.parent:
            listings.append(path)
        return real(path)

    counts = []
    for copy_edits in (True, False):
        assert bridges.register_app(APP).errors == []
        with monkeypatch.context() as patch:
            patch.setattr(Path, "iterdir", _iterdir)
            assert bridges._deregister_agents(APP, copy_edits=copy_edits) == 1
        counts.append(len(listings))
        listings.clear()

    assert counts[0] == counts[1]


def test_a_file_kept_under_another_name_still_leaves_the_list_of_agents(
    app: _Installed, monkeypatch: pytest.MonkeyPatch
) -> None:
    refreshed: list[bool] = []
    monkeypatch.setattr(
        bridges, "schedule_materialized_agents_refresh", lambda: refreshed.append(True)
    )
    app.break_record()
    _no_copy(monkeypatch)

    assert bridges._deregister_agents(APP, copy_edits=True) == 1
    assert refreshed == [True]


@pytest.mark.parametrize("no_link", [False, True], ids=["linked", "lost"])
def test_a_repair_that_cannot_copy_keeps_the_file_under_another_name(
    app: _Installed,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    told: list[str],
    no_link: bool,
) -> None:
    app.break_record()
    with monkeypatch.context() as patch:
        _no_copy(patch)
        if no_link:
            patch.setattr(apps.agent_copies.os, "link", _refuse_link)
        _install_again(app, tmp_path)

    assert app.spec()["description"] == "v1"
    assert app.copies() == ([] if no_link else [app.copy.name + "-1"])
    if not no_link:
        assert app.copy.with_name(app.copy.name + "-1").read_bytes() == app.before
    assert len(told) == 1


def _refuse_link(*args: Any, **kwargs: Any) -> None:
    raise OSError(errno.EPERM, "no links here")


@pytest.mark.parametrize(
    "content", [b'{"model": "half', b'{"model": "x\xff", "description": "mine"}']
)
def test_a_file_no_reader_can_parse_is_kept_whole_and_goes_into_no_new_file(
    app: _Installed, told: list[str], content: bytes
) -> None:
    app.before = content
    app.agent.write_bytes(app.before)

    _refuse_unread(app)
    assert app.copied()
    app.heal()
    bridges.register_app(APP)

    assert app.spec()["description"] == "v1" and app.spec()["model"] == "auto"
    assert app.copies() == [app.copy.name + "-1"]
    assert len(told) == 1 and app.copy.name + "-1" in told[0]


def test_edits_made_since_the_copy_win_and_the_owner_is_told_once(
    app: _Installed, told: list[str]
) -> None:
    _refuse_unread(app)
    newer = {**json.loads(app.before), "model": "another-model"}
    app.agent.write_text(json.dumps(newer), encoding="utf-8")
    app.heal()

    bridges.register_app(APP)
    bridges.register_app(APP)

    assert app.spec()["model"] == "another-model"
    assert app.copies() == [app.copy.name + "-1"]
    assert len(told) == 1


def test_a_second_failed_read_keeps_the_first_copy(app: _Installed) -> None:
    _refuse_unread(app)
    bridges.register_app(APP)
    bridges.refresh_app_agents(APP)

    assert app.copied() and app.copies() == [app.copy.name]


def test_no_session_can_open_a_copy(app: _Installed) -> None:
    def named() -> list[str]:
        return [path.name for path in app.agent.parent.glob("*.json") if APP in path.name]

    before = named()
    _refuse_unread(app)

    assert app.copied()
    assert before and named() == []


@pytest.mark.parametrize("entry", ENTRIES)
@pytest.mark.parametrize("readable", [True, False], ids=["reads", "unreadable"])
def test_trust_the_owner_took_away_removes_the_file_and_its_copy(
    app: _Installed, entry: str, readable: bool
) -> None:
    _refuse_unread(app)
    assert app.copied()
    app.agent.write_bytes(app.before)
    _grant(app.home, apps_trusted=[])
    if readable:
        app.heal()

    ENTRIES[entry]()

    if entry == "boot" and not readable:
        assert app.copies() == [app.copy.name]  # a start lists only what reads
        app.heal()
        ENTRIES[entry]()
    assert app.gone()


@pytest.mark.asyncio
async def test_a_revoke_leaves_no_agent_after_a_copy_that_failed(
    app: _Installed, monkeypatch: pytest.MonkeyPatch
) -> None:
    with monkeypatch.context() as patch:
        _no_copy(patch)
        _refuse_unread(app)
    routes = _make_app(dashboard_user="owner")
    routes.router.add_delete("/api/security/trusted-apps/{name}", api_trusted_app_revoke)

    async with TestClient(TestServer(routes)) as client:
        resp = await client.delete(f"/api/security/trusted-apps/{APP}")
        assert resp.status == 200, await resp.text()

    assert app.gone()


@pytest.mark.parametrize("unread", ["config.json", "config.local.json", "app_admission.json"])
@pytest.mark.parametrize("entry", ENTRIES)
def test_a_settings_file_that_does_not_read_is_no_clear_no(
    app: _Installed, entry: str, unread: str
) -> None:
    if unread == "app_admission.json" and entry != "boot":
        pytest.skip("only a start asks the admission policy")
    _refuse_unread(app)
    assert app.copied()
    app.heal()
    settings = app.home / unread
    saved = settings.read_bytes() if settings.exists() else None
    settings.write_bytes(b"{")

    ENTRIES[entry]()

    if unread != "config.local.json":  # an overlay that does not read leaves the trust
        assert app.copied()
    if saved is None:
        settings.unlink()
    else:
        settings.write_bytes(saved)
    _gateway_start()
    assert app.edits() == _EDITS
    assert app.copies() == []


@pytest.mark.parametrize("entry", ENTRIES)
def test_trust_for_another_repository_copies_nothing(app: _Installed, entry: str) -> None:
    _trust(app.home, "https://example.test/someone/else")

    ENTRIES[entry]()

    assert app.gone()


@pytest.mark.asyncio
@pytest.mark.parametrize("readable", [True, False], ids=["reads", "unreadable"])
async def test_the_revoke_route_removes_the_copy(app: _Installed, readable: bool) -> None:
    _refuse_unread(app)
    assert app.copied()
    if readable:
        app.heal()
    routes = _make_app(dashboard_user="owner")
    routes.router.add_delete("/api/security/trusted-apps/{name}", api_trusted_app_revoke)

    async with TestClient(TestServer(routes)) as client:
        resp = await client.delete(f"/api/security/trusted-apps/{APP}")
        assert resp.status == 200, await resp.text()

    assert app.gone()


@pytest.mark.asyncio
async def test_a_teardown_that_withdraws_trust_removes_the_copy(app: _Installed) -> None:
    """As when the owner turns off the setting that trusts every app."""
    _refuse_unread(app)
    assert app.copied()

    await teardown_app_runtime(APP, {}, withdrawing_trust=True)

    assert app.gone()


@pytest.mark.parametrize("signature", ["manifest-unread", "refused"])
def test_only_an_admission_check_without_a_manifest_copies(
    app: _Installed, monkeypatch: pytest.MonkeyPatch, signature: str
) -> None:
    if signature == "manifest-unread":
        monkeypatch.setattr(manager, "get_app_manifest", lambda name: None)
    monkeypatch.setattr(
        "kiro_crew.apps.admission.app_admission_denied", lambda *a, **k: "not signed"
    )

    _gateway_start()

    assert app.started == []
    assert app.copied() if signature == "manifest-unread" else app.gone()


def test_turning_the_app_off_removes_its_file_without_a_copy(app: _Installed) -> None:
    assert manager.disable_app(APP).ok
    bridges.deregister_app(APP)

    assert app.gone()


@pytest.mark.parametrize("stuck", [False, True], ids=["removed", "stuck"])
def test_an_uninstall_ends_the_copy_and_a_later_app_never_takes_it(
    app: _Installed, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, told: list[str], stuck: bool
) -> None:
    _refuse_unread(app)
    app.heal()
    real_unlink = Path.unlink

    def _unlink(path: Path, missing_ok: bool = False) -> None:
        if path == app.copy:
            raise PermissionError(errno.EACCES, "in use", str(path))
        real_unlink(path, missing_ok=missing_ok)

    with monkeypatch.context() as patch:
        if stuck:
            patch.setattr(Path, "unlink", _unlink)
        result = manager_uninstall.uninstall_app(APP)

    assert result.ok, result.error
    assert app.copies() == ([app.copy.name] if stuck else [])
    assert (str(app.copy) in result.message) is stuck
    _install_again(app, tmp_path)
    assert app.spec()["description"] == "v1" and app.spec()["model"] == "auto"
    assert app.copies() == ([app.copy.name + "-1"] if stuck else [])
    assert len(told) == int(stuck)


@pytest.mark.parametrize("unread", ["copy", "install"])
def test_a_copy_that_does_not_read_for_a_moment_waits_for_the_next_registration(
    app: _Installed, monkeypatch: pytest.MonkeyPatch, told: list[str], unread: str
) -> None:
    def _fail(*args: Any) -> None:
        raise OSError(errno.EIO, "read failed")

    _refuse_unread(app)
    app.heal()
    with monkeypatch.context() as patch:
        if unread == "copy":
            patch.setattr(apps.agent_copies, "read_copy", _fail)
        else:
            patch.setattr(apps.agent_copies, "install_id", lambda name: "")
        assert bridges.register_app(APP).errors == []
    assert app.copies() == [app.copy.name] and told == []

    bridges.register_app(APP)

    assert app.edits() == _EDITS
    assert app.copies() == []


@pytest.mark.parametrize("entry", ENTRIES)
def test_a_template_record_no_parser_can_take_never_keeps_the_file(
    app: _Installed, monkeypatch: pytest.MonkeyPatch, entry: str
) -> None:
    app.agent.with_suffix(".template").write_text("[" * 200_000, encoding="utf-8")
    _break_after(monkeypatch, app, entry)

    ENTRIES[entry]()

    assert app.copied()


def test_a_copy_with_a_record_of_the_wrong_kind_stops_no_registration(app: _Installed) -> None:
    _refuse_unread(app)
    app.heal()
    body = json.loads(app.copy.read_text(encoding="utf-8"))
    app.copy.write_text(json.dumps({**body, "record": ["not", "a", "dict"]}), encoding="utf-8")

    assert bridges.register_app(APP).errors == []
    assert app.edits() == _EDITS


def test_a_notice_from_before_the_gateway_can_notify_is_told_once_it_can(app: _Installed) -> None:
    _refuse_unread(app)
    bridges.keep_agent_edits_over_repair(
        APP, earlier_install=apps.agent_copies.install_id(APP), source="builtin"
    )
    told: list[str] = []

    for _ in range(2):
        apps.agent_copies.set_owner_notifier(lambda _title, body: told.append(body))

    assert len(told) == 1


def test_a_builtins_fresh_record_does_not_take_another_apps_copy(
    app: _Installed, told: list[str]
) -> None:
    _refuse_unread(app)

    bridges.keep_agent_edits_over_repair(
        APP, earlier_install=apps.agent_copies.install_id(APP), source="builtin"
    )

    assert app.copies() == [app.copy.name + "-1"]
    assert len(told) == 1


def test_a_failed_extra_read_never_skips_the_prune(
    app: _Installed, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    def _fail(name: str) -> bool:
        raise OSError(errno.EIO, "stat failed")

    shipped = _tree(tmp_path / "shipped" / APP, agents=[])
    monkeypatch.setattr(bridges, "builtin_owns_installed", _fail)
    monkeypatch.setattr(
        bridges,
        "_registration_source",
        lambda name: (AppManifest.from_json_file(shipped / "app.json"), shipped),
    )

    bridges.reconcile_enabled_app_resources(APP)

    assert app.copied()


@pytest.mark.parametrize("refused_first", [True, False], ids=["copied-before", "still-there"])
def test_a_repair_from_another_repository_does_not_take_the_edits(
    app: _Installed, tmp_path: Path, told: list[str], refused_first: bool
) -> None:
    if refused_first:
        _refuse_unread(app)
    else:
        app.break_record()

    _install_again(app, tmp_path, "https://example.test/someone/else")

    assert app.spec()["description"] == "v1" and app.spec()["model"] == "auto"
    assert app.copies() == [app.copy.name + "-1"]
    assert len(told) == 1


def test_edits_from_another_repository_never_wait_under_the_new_install(
    app: _Installed, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def _held(*args: Any) -> None:
        raise PermissionError(errno.EACCES, "held by a scanner")

    app.break_record()
    monkeypatch.setattr(apps.agent_copies, "put_aside", _held)

    _install_again(app, tmp_path, "https://example.test/someone/else")

    assert app.spec()["description"] == "v1" and app.spec()["model"] == "auto"


def test_a_registration_never_takes_a_copy_made_from_another_source(
    app: _Installed, told: list[str]
) -> None:
    _refuse_unread(app)
    app.heal()
    body = json.loads(app.copy.read_text(encoding="utf-8"))
    body["record"][apps.agent_copies.SOURCE_KEY] = apps.agent_copies.source_note(
        "https://example.test/b"
    )
    app.copy.write_text(json.dumps(body), encoding="utf-8")

    assert bridges.register_app(APP).errors == []

    assert app.spec()["description"] == "v1" and app.spec()["model"] == "auto"
    assert app.copies() == [app.copy.name + "-1"]
    assert len(told) == 1


@pytest.mark.parametrize("refused_first", [True, False], ids=["copied-before", "still-there"])
def test_a_reinstall_that_repairs_the_record_keeps_the_edits(
    app: _Installed, tmp_path: Path, told: list[str], refused_first: bool
) -> None:
    if refused_first:
        _refuse_unread(app)
    else:
        app.break_record()

    _install_again(app, tmp_path)

    assert app.edits() == _EDITS
    assert app.copies() == [] and told == []


def test_a_repair_over_a_copy_of_the_wrong_kind_keeps_the_edits(
    app: _Installed, tmp_path: Path
) -> None:
    app.copy.write_text(
        json.dumps({"install": "x", "record": None, "spec": ["not", "text"]}), encoding="utf-8"
    )
    app.break_record()

    _install_again(app, tmp_path)

    assert app.edits() == _EDITS
    assert app.copies() == [app.copy.name + "-1"]


def test_a_builtin_that_takes_over_an_unread_record_keeps_the_edits(
    app: _Installed, monkeypatch: pytest.MonkeyPatch, told: list[str]
) -> None:
    shipped = json.loads((manager.app_dir(APP) / "app.json").read_text(encoding="utf-8"))
    monkeypatch.setattr(manager_builtins, "_BUILTIN_APPS", [{**shipped, "agents": []}])
    monkeypatch.setattr(manager_builtins, "discover_builtin_apps", lambda: [])
    app.break_record()

    manager.register_builtin_apps()

    kept = app.copy.with_name(app.copy.name + "-1")
    assert json.loads(kept.read_text(encoding="utf-8"))["spec"].encode() == app.before
    assert len(told) == 1


@pytest.mark.parametrize("entry", REGISTRATIONS)
@pytest.mark.parametrize("when", ["from-the-start", "after-a-read"])
def test_a_former_builtins_file_is_copied_before_the_packages_manifest_prunes_it(
    app: _Installed, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, entry: str, when: str
) -> None:
    """The package's copy, which declares no agent, stands in while the record does not read."""
    shipped = _tree(tmp_path / "shipped" / APP, agents=[])
    monkeypatch.setattr(execution, "_shipped_builtin_apps", lambda: ((shipped, APP),))
    monkeypatch.setattr(builtin_adoption, "adoption_pin_names", lambda: frozenset({APP}))
    assert execution.shipped_builtin_app_root(APP) is None
    with monkeypatch.context() as patch:
        if when == "from-the-start":
            app.break_record()
        else:
            _break_after(patch, app, entry)
        REGISTRATIONS[entry]()

    assert app.copied() or app.edits() == _EDITS
    app.heal()
    _gateway_start()
    assert app.edits() == _EDITS
    assert app.copies() == []
