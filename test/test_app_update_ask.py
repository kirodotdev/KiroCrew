"""A pressed Update asks once for what the new version gains at once (``apps.update_ask``).

``test/fixtures/app_update_added.json`` names every such permission. The dashboard's test
reads the same file and pins that each has words, so a new permission cannot be added
without someone deciding whether an update waits for it and what the person reads.
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

import pytest

from kiro_crew.apps import update_ask, update_consent
from kiro_crew.apps.manifest import AppManifest

_ADDED = json.loads(
    (Path(__file__).parent / "fixtures" / "app_update_added.json").read_text(encoding="utf-8")
)
_BASE: dict[str, Any] = {
    "name": "demo",
    "version": "1.0.0",
    "displayName": "Demo",
    "description": "x",
    "author": "x",
}


def _manifest(version: str = "1.0.0", **extra: Any) -> AppManifest:
    return AppManifest.from_dict({**_BASE, "version": version, **extra})


def _gain(agent: str, *modes: str) -> dict[str, Any]:
    return {"agents": [agent], "memoryModes": list(modes)}


def _consent(old: AppManifest, new: AppManifest) -> str:
    with update_ask.asking(None):
        asks = update_ask.question(old, new)
    assert asks is not None
    return asks["consent"]


class TestWhatCounts:
    def test_the_fixture_names_every_permission_that_works_at_once(self):
        from kiro_crew.apps.manager_records import STAGED_GRANT_FAMILIES

        compared = {
            *update_consent._LIST_FIELDS,
            *update_consent._BOOL_FIELDS,
            *("browserRecipes", "chatLaunch", "memory"),
        }
        at_once = compared - set(STAGED_GRANT_FAMILIES) - set(update_ask._SESSION_CONTROL)
        assert set(_ADDED["permissions"]) == at_once

    def test_everything_new_is_listed_and_nothing_else(self):
        # A named ``mcpTools`` list widens only against another list.
        old = _manifest(permissions={"mcpTools": ["list_skills"]})
        added = update_ask.additions(old, _manifest("2.0.0", **_ADDED))
        assert added["permissions"] == _ADDED["permissions"]
        assert [w["id"] for w in added["desktop"]["windows"]] == ["pet"]
        assert [s["id"] for s in added["desktop"]["shortcuts"]] == ["grab"]
        assert update_ask.additions(_manifest(**_ADDED), _manifest("2.0.0", **_ADDED)) == {}

    def test_a_grant_that_waits_on_the_apps_page_is_not_asked_twice(self):
        new = _manifest(
            "2.0.0", permissions={"api": ["/api/chat"], "pods": True, "sessionApproval": True}
        )
        assert update_ask.additions(_manifest(), new) == {}

    def test_a_list_that_only_gets_narrower_asks_nothing(self):
        old = _manifest(permissions={"exposeToApps": ["*"]})
        assert update_ask.additions(old, _manifest(permissions={"exposeToApps": ["notes"]})) == {}

    @pytest.mark.parametrize("value", [False, None])
    def test_memory_turned_off_in_words_asks_nothing(self, value):
        assert update_ask.additions(_manifest(), _manifest(permissions={"memory": value})) == {}

    def test_only_the_new_entries_and_windows_are_named(self):
        window = {"id": "pet", "entry": "pet.mjs", "kind": "overlay"}
        old = _manifest(permissions={"exposeToApps": ["a"]}, desktop={"windows": [window]})
        second = {"id": "chat", "entry": "c.mjs", "kind": "panel", "width": 400, "height": 500}
        new = _manifest(
            permissions={"exposeToApps": ["a", "b"]}, desktop={"windows": [window, second]}
        )
        added = update_ask.additions(old, new)
        assert added["permissions"] == {"exposeToApps": ["b"]}
        assert [w["id"] for w in added["desktop"]["windows"]] == ["chat"]

    def test_every_added_thing_has_a_line_for_the_terminal(self):
        lines = update_ask.added_lines(_ADDED)
        whole = [line for line in lines if not line.startswith("  ")]
        assert len(whole) == len(_ADDED["permissions"]) + 2
        assert not set(lines) & set(_ADDED["permissions"])

    def test_a_line_leaves_out_nothing_of_a_long_list(self):
        tools = [f"tool_{n}_{'x' * 200}" for n in range(40)]
        lines = update_ask.added_lines({"permissions": {"mcpTools": tools}})
        assert all(len(line) < 2_000 for line in lines)
        assert all(any(tool in line for line in lines) for tool in tools)

    def test_a_line_says_what_about_a_known_thing_is_new(self):
        shortcut = {"id": "s", "accelerator": "Alt+M", "platformAccelerators": {"macos": "Cmd+M"}}
        pet = {"id": "pet", "kind": "overlay", "openOnEnable": True, "displays": "all"}
        windows = [pet, {"id": "chat", "kind": "panel"}]
        launch = {"keyPrefix": "demo-", "agents": ["a"], "folder": "F", "memoryModes": ["off"]}
        lines = update_ask.added_lines(
            {
                "permissions": {"chatLaunch": {**launch, "ownKey": True}},
                "desktop": {"windows": windows, "shortcuts": [shortcut]},
            }
        )
        assert lines == [
            "Open chats for you with: a",
            "  under the chat key demo or demo-...",
            "  in the folder F",
            "  memory: off",
            "Desktop windows: pet (see-through, over every display, opens by itself), "
            "chat (above other windows)",
            "Keyboard shortcuts that work in every program: s: Alt+M / Cmd+M on macos",
        ]

    @pytest.mark.parametrize(
        "change, added, lines",
        [
            (
                {"agents": ["a", "b"]},
                {"agents": ["b"], "gains": [_gain("b", "persistent")]},
                ["Open chats for you with: b", "  memory with b: persistent"],
            ),
            (
                {"memoryModes": ["persistent", "incognito"]},
                {"gains": [_gain("a", "incognito")]},
                ["Open chats for you, now", "  memory with a: incognito"],
            ),
            (
                {"agents": ["b", "a"], "memoryModes": ["persistent", "incognito"]},
                {
                    "agents": ["b"],
                    "gains": [_gain("b", "persistent", "incognito"), _gain("a", "incognito")],
                },
                [
                    "Open chats for you with: b",
                    "  memory with b: persistent, incognito",
                    "  memory with a: incognito",
                ],
            ),
            (
                {"folder": "New", "memoryModes": ["persistent", "incognito"]},
                {"folder": "New", "gains": [_gain("a", "persistent", "incognito")]},
                [
                    "Open chats for you, now",
                    "  in the folder New",
                    "  memory with a: persistent, incognito",
                ],
            ),
            (
                {"keyPrefix": "demo-x-"},
                {"keyPrefix": "demo-x-", "gains": [_gain("a", "persistent")]},
                [
                    "Open chats for you, now",
                    "  under the chat key demo-x-...",
                    "  memory with a: persistent",
                ],
            ),
        ],
        ids=["an agent", "a memory mode", "both", "a folder and a memory mode", "a key"],
    )
    def test_of_a_changed_chat_launch_only_the_change_is_named(self, change, added, lines):
        launch = {"keyPrefix": "demo-", "agents": ["a"], "folder": "Old"}
        new = _manifest("2.0.0", permissions={"chatLaunch": {**launch, **change}})
        found = update_ask.additions(_manifest(permissions={"chatLaunch": launch}), new)
        assert found == {"permissions": {"chatLaunch": {"changed": True, **added}}}
        assert update_ask.added_lines(found) == lines

    def test_the_yes_covers_what_is_shown_of_a_window_and_no_more(self):
        def consent(**changes: Any) -> str:
            window = {"id": "chat", "entry": "c.mjs", "kind": "panel", "width": 400, "height": 500}
            new = _manifest("2.0.0", desktop={"windows": [{**window, **changes}]})
            return _consent(_manifest(), new)

        assert consent() == consent(width=600, entry="d.mjs")
        assert len({consent(), consent(openOnEnable=True), consent(id="other")}) == 3
        kinds = [{"id": "chat", "kind": k} for k in ("overlay", "panel", "background")]
        assert len({update_ask._window(window) for window in kinds}) == 3


class TestTheYes:
    def test_an_agent_that_comes_back_beside_a_new_memory_mode_is_asked_about(self):
        """The installed app opened chats with both, but never persistent ones."""

        def launch(version: str, *agents: str, modes: list[str]) -> AppManifest:
            value = {"keyPrefix": "demo-", "agents": list(agents), "memoryModes": modes}
            return _manifest(version, permissions={"chatLaunch": value})

        old = launch("1.0.0", "writer", "editor", modes=["incognito"])
        both = ["persistent", "incognito"]
        shown = launch("2.0.0", "writer", modes=both)
        yes = _consent(old, shown)
        with update_ask.asking(yes):
            assert update_ask.question(old, shown) is None
            asks = update_ask.question(old, launch("2.0.0", "writer", "editor", modes=both))
        assert asks is not None
        assert asks["added"]["permissions"]["chatLaunch"]["gains"] == [
            {"agents": ["editor", "writer"], "memoryModes": ["persistent"]}
        ]

    @pytest.mark.parametrize(
        "hidden",
        [
            {"agents": ["demo", "other"]},
            {"folder": "Elsewhere"},
            {"memoryModes": ["persistent", "incognito"]},
            {"keyPrefix": "demo-x-", "ownKey": None},
        ],
        ids=lambda change: next(iter(change)),
    )
    def test_the_yes_covers_the_whole_chat_launch(self, hidden):
        """Even a part the list would leave out: the same list with another launch is no yes."""
        whole = _ADDED["permissions"]["chatLaunch"]
        changed = {k: v for k, v in {**whole, **hidden}.items() if v is not None}
        added = {"permissions": {"chatLaunch": {"changed": True}}}
        digests = {
            update_ask.consent_for(_manifest(permissions={"chatLaunch": value}), added)
            for value in (whole, changed)
        }
        assert len(digests) == 2

    @pytest.mark.parametrize("family", [*_ADDED["permissions"], "windows", "shortcuts"])
    def test_what_can_change_under_one_yes_was_allowed_before(self, family):
        """For each permission: anything it gains beyond the installed app is another list."""
        desktop = family in ("windows", "shortcuts")
        value = _ADDED["desktop" if desktop else "permissions"][family]

        def app(version: str, value: Any) -> AppManifest:
            if value is None:
                return _manifest(version)
            if not desktop:
                return _manifest(version, permissions={family: value})
            windows = _ADDED["desktop"]["windows"]
            return _manifest(version, desktop={"windows": windows, family: value})

        old = app("1.0.0", ["list_skills"] if family == "mcpTools" else None)
        yes = _consent(old, app("2.0.0", value))
        more: Any = {
            "chatLaunch": lambda: {**value, "agents": ["demo", "other"]},
            "memory": lambda: "everything",
            "windows": lambda: [{**value[0], "openOnEnable": True}],
            "shortcuts": lambda: [{**value[0], "accelerator": "CommandOrControl+Shift+K"}],
        }
        if value is True:
            return  # On or off: there is nothing more to gain.
        larger = more[family]() if family in more else [*value, "another"]
        assert _consent(old, app("2.0.0", larger)) != yes

    def test_one_binding_and_one_list_are_asked_about_once_however_they_are_written(self):
        def app(accelerator: str, *agents: str, windows: list[str]) -> AppManifest:
            sized = {"entry": "w.mjs", "kind": "panel", "width": 400, "height": 500}
            launch = {"keyPrefix": "demo-", "agents": list(agents)}
            return _manifest(
                "2.0.0",
                permissions={"chatLaunch": launch},
                desktop={
                    "windows": [{"id": name, **sized} for name in windows],
                    "shortcuts": [{"id": "s", "accelerator": accelerator, "window": "a"}],
                },
            )

        first = app("Control+Shift+M", "x", "y", windows=["a", "b"])
        assert first.desktop is not None and not first.desktop.errors
        same = app("Shift+Ctrl+m", "y", "x", windows=["b", "a"])
        other = app("Control+Shift+K", "x", "y", windows=["a", "b"])
        old = _manifest()
        assert _consent(old, first) == _consent(old, same) != _consent(old, other)
        # Two under one id, which a self-managed app can declare, are both covered.
        twice = [{"id": "s", "accelerator": f"Ctrl+Shift+{key}", "window": "a"} for key in "MK"]
        window = {"id": "a", "entry": "w.mjs", "kind": "panel", "width": 400, "height": 500}

        def doubled(*shortcuts: dict[str, Any]) -> AppManifest:
            desktop = {"windows": [window], "shortcuts": list(shortcuts)}
            return _manifest("2.0.0", desktop=desktop)

        changed = {**twice[0], "accelerator": "Ctrl+Shift+J"}
        yes = _consent(old, doubled(*twice))
        assert _consent(old, doubled(*reversed(twice))) == yes
        assert _consent(old, doubled(changed, twice[1])) != yes
        # It is shown as the manifest writes it.
        shown = update_ask.additions(old, same)["desktop"]["shortcuts"]
        assert shown == [{"id": "s", "accelerator": "Shift+Ctrl+m"}]

    def test_it_covers_one_version_and_one_list(self):
        old, new = _manifest(), _manifest("2.0.0", permissions={"cron": True})
        assert update_ask.question(old, new) is None  # nobody pressed Update
        with update_ask.asking(None):
            asks = update_ask.question(old, new)
        assert asks is not None and asks["added"] == {"permissions": {"cron": True}}
        with update_ask.asking(asks["consent"]):
            assert update_ask.question(old, new) is None
            later = _manifest("2.0.1", permissions={"cron": True})
            more = _manifest("2.0.0", permissions={"cron": True, "spawn": True})
            assert update_ask.question(old, later) is not None
            assert update_ask.question(old, more) is not None

    def test_an_installed_manifest_that_cannot_be_read_makes_all_of_it_new(self):
        with update_ask.asking(None):
            asks = update_ask.question(None, _manifest(permissions={"cron": True}))
        # Its tool list too: an empty one means every tool, and what it was is not known.
        assert asks is not None and asks["added"] == {"permissions": {"cron": True, "mcpTools": []}}

    def test_an_update_whose_manifest_changes_on_the_way_goes_through_after_a_yes_to_each(self):
        """A build that adds one thing and a script that adds another ask once each."""
        old = _manifest()
        built = _manifest("2.0.0", permissions={"cron": True})
        after_script = _manifest("2.0.0", permissions={"cron": True, "spawn": True})
        with update_ask.asking(None):
            first = update_ask.question(old, built)
        assert first is not None
        with update_ask.asking(first["consent"]):
            assert update_ask.question(old, built) is None
            second = update_ask.question(old, after_script)
        assert second is not None
        with update_ask.asking(second["consent"]):
            assert update_ask.question(old, built) is None
            assert update_ask.question(old, after_script) is None
            other = _manifest("2.0.0", permissions={"network": True})
            assert update_ask.question(old, other) is not None

    def test_a_yes_is_for_one_app(self):
        old, new = _manifest(), _manifest("2.0.0", permissions={"cron": True})
        with update_ask.asking(None):
            asks = update_ask.question(old, new)
        assert asks is not None
        with update_ask.asking(asks["consent"]):
            assert update_ask.question(old, new) is None
            twin = AppManifest.from_dict({**new.to_dict(), "name": "other"})
            assert update_ask.question(old, twin) is not None

    def test_a_version_that_never_settles_ends_with_an_error_and_no_question(self):
        """A build that writes its own time into the version is another one each time."""
        old = _manifest()
        yes: Any = None
        for build in range(9):
            with update_ask.asking(yes):
                new = _manifest(f"2.0.0+{build}", permissions={"cron": True})
                asks = update_ask.question(old, new)
            assert asks is not None
            assert (asks["consent"] is None) is (build == 8)
            yes = asks["consent"]
        assert "nobody can agree to it" in update_ask.refusal("demo", asks)["error"]

    @pytest.mark.parametrize("wrong", ["many", "list", "true", "empty", "a word in it"])
    def test_only_what_this_gateway_gave_counts_as_a_yes(self, wrong):
        """Anything else is no consent at all, and is never cut to something that fits."""
        old, new = _manifest(), _manifest("2.0.0", permissions={"cron": True})
        with update_ask.asking(None):
            asks = update_ask.question(old, new)
        assert asks is not None
        yes = asks["consent"]
        given = {
            "many": ".".join(["0" * 64] * 8 + [yes]),
            "list": [yes],
            "true": True,
            "empty": "",
            "a word in it": f"yes.{yes}",
        }[wrong]
        with update_ask.asking(given):
            assert update_ask.question(old, new, early=True) is not None
            again = update_ask.question(old, new)
        assert again == asks
        with update_ask.asking(".".join(["0" * 64] * 7 + [yes])):
            assert update_ask.question(old, new) is None

    def test_an_early_look_leaves_a_request_with_a_digest_to_the_last_check(self):
        old, new = _manifest(), _manifest("2.0.0", permissions={"cron": True})
        with update_ask.asking(None):
            assert update_ask.question(old, new, early=True) is not None
        with update_ask.asking("0" * 64):
            assert update_ask.question(old, new, early=True) is None
            assert update_ask.question(old, new) is not None


@pytest.fixture()
def home(tmp_path, monkeypatch):
    from apps_routes_coverage_helpers import _setup_env

    return _setup_env(tmp_path, monkeypatch)


@pytest.fixture()
def stopped(monkeypatch):
    """The backend stops an update made, in order."""
    import kiro_crew.apps.routes as routes_mod

    calls: list[str] = []
    monkeypatch.setattr(routes_mod, "stop_app_backend", calls.append)
    monkeypatch.setattr(routes_mod, "start_app_backend", lambda n: None)
    return calls


def _recorded(monkeypatch) -> list[tuple[str, str]]:
    """The security log's rows about an update's permissions: outcome and what it names."""
    import kiro_crew.sel as sel_module

    rows: list[tuple[str, str]] = []
    log_class = type(sel_module.sel())
    write = log_class.log_api_access

    def _log(self: Any, **row: Any) -> Any:
        if row.get("operation") == "update_permissions":
            rows.append((row["outcome"], row["resources"]))
        return write(self, **row)

    # Patched on the class: a patch on the singleton instance is undone by setting
    # the bound method back on the instance, which then hides every later class
    # patch of this method for the rest of the worker.
    monkeypatch.setattr(log_class, "log_api_access", _log)
    return rows


def _installed_version() -> str:
    from apps_routes_coverage_helpers import APP

    from kiro_crew.apps.manager import get_app_manifest

    manifest = get_app_manifest(APP)
    assert manifest is not None
    return manifest.version


class TestALocalFolder:
    @staticmethod
    def _publish(tmp_path, **changes: Any) -> None:
        from apps_routes_coverage_helpers import APP

        path = tmp_path / "source" / APP / "app.json"
        manifest = json.loads(path.read_text(encoding="utf-8"))
        path.write_text(json.dumps({**manifest, **changes}), encoding="utf-8")

    @pytest.mark.asyncio
    async def test_it_asks_before_the_app_is_stopped_then_updates(self, tmp_path, home, stopped):
        from apps_routes_coverage_helpers import APP, _install

        from kiro_crew.apps.routes_install import apply_app_update

        _install(tmp_path)
        self._publish(tmp_path, version="1.1.0", permissions={"network": True})

        status, body = await apply_app_update(APP)
        assert (status, body["code"]) == (409, update_ask.ASK_CODE)
        assert (body["version"], body["added"]) == ("1.1.0", {"permissions": {"network": True}})
        assert (stopped, _installed_version()) == ([], "1.0.0")

        status, body = await apply_app_update(APP, permissions_consent=body["consent"])
        assert status == 200, body
        assert _installed_version() == "1.1.0"

    @pytest.mark.asyncio
    async def test_a_yes_to_an_older_list_asks_again(self, tmp_path, home, stopped):
        from apps_routes_coverage_helpers import APP, _install

        from kiro_crew.apps.routes_install import apply_app_update

        _install(tmp_path)
        self._publish(tmp_path, version="1.1.0", permissions={"network": True})
        _, first = await apply_app_update(APP)
        self._publish(tmp_path, version="1.1.0", permissions={"network": True, "cron": True})

        status, body = await apply_app_update(APP, permissions_consent=first["consent"])
        assert (status, body["code"]) == (409, update_ask.ASK_CODE)
        assert body["added"] == {"permissions": {"network": True, "cron": True}}
        assert (stopped, _installed_version()) == ([], "1.0.0")

    @pytest.mark.asyncio
    async def test_an_update_that_adds_nothing_does_not_ask(self, tmp_path, home, stopped):
        from apps_routes_coverage_helpers import APP, _install

        from kiro_crew.apps.routes_install import apply_app_update

        _install(tmp_path, permissions={"network": True})
        self._publish(tmp_path, version="1.1.0")
        status, body = await apply_app_update(APP)
        assert status == 200, body
        assert _installed_version() == "1.1.0"

    @pytest.mark.asyncio
    async def test_update_app_has_the_last_word(self, tmp_path, home, stopped, monkeypatch):
        """A folder that changes after the first look is asked for in ``update_app`` itself."""
        from apps_routes_coverage_helpers import APP, _install

        from kiro_crew.apps.routes_install import apply_app_update

        _install(tmp_path)
        self._publish(tmp_path, version="1.1.0", permissions={"network": True})
        monkeypatch.setattr(update_ask, "folder_question", lambda name, source, **_: None)
        status, body = await apply_app_update(APP)
        assert (status, body["code"]) == (409, update_ask.ASK_CODE)
        assert body["consent"] and _installed_version() == "1.0.0"

    @pytest.mark.asyncio
    async def test_a_manifest_that_changes_during_the_copy_is_not_installed(
        self, tmp_path, home, stopped, monkeypatch
    ):
        """The folder is not locked: what is installed is what the person said yes to."""
        from apps_routes_coverage_helpers import APP, _install

        from kiro_crew.apps import manager
        from kiro_crew.apps.routes_install import apply_app_update

        _install(tmp_path)
        self._publish(tmp_path, version="1.1.0", permissions={"network": True})
        _, asked = await apply_app_update(APP)
        copy = manager.copy_app_tree_as_installed

        def _changed_first(*args: Any, **kwargs: Any) -> None:
            self._publish(tmp_path, permissions={"network": True, "chatSlots": True})
            copy(*args, **kwargs)

        monkeypatch.setattr(manager, "copy_app_tree_as_installed", _changed_first)
        status, body = await apply_app_update(APP, permissions_consent=asked["consent"])
        assert status == 400 and "changed while the app was being copied" in body["error"]
        assert _installed_version() == "1.0.0"

    @pytest.mark.asyncio
    async def test_the_refusal_and_the_yes_are_on_record(
        self, tmp_path, home, stopped, monkeypatch
    ):
        from apps_routes_coverage_helpers import APP, _install

        from kiro_crew.apps.routes_install import apply_app_update

        _install(tmp_path)
        rows = _recorded(monkeypatch)
        self._publish(tmp_path, version="1.1.0", permissions={"network": True})
        _, asked = await apply_app_update(APP)
        assert rows == [("rejected", f"name={APP!r} version=1.1.0 added=network")]
        await apply_app_update(APP, permissions_consent=asked["consent"])
        assert rows[1:] == [("allowed", f"name={APP!r} version=1.1.0 added=network")]


class TestARegistry:
    @pytest.fixture()
    def published(self, monkeypatch):
        """A registry whose newest version adds a schedule; the clone is recorded."""
        from apps_routes_coverage_helpers import APP

        import kiro_crew.apps.registry as registry
        import kiro_crew.apps.routes as routes_mod

        entry = {"name": APP, "repo": "https://example.com/cov-test-app.git", "branch": "main"}
        manifest = {**_BASE, "name": APP, "version": "1.1.0", "permissions": {"cron": True}}
        cloned: list[str] = []

        async def _fetch(*args: Any, **kwargs: Any) -> dict:
            return manifest

        async def _clone(*args: Any, **kwargs: Any) -> dict:
            cloned.append("clone")
            return {"ok": False, "name": APP, "error": "stop here"}

        monkeypatch.setattr(routes_mod, "git_unavailable_refusal", lambda n: None)
        monkeypatch.setattr(registry, "git_unavailable_refusal", lambda n: None)
        monkeypatch.setattr(registry, "_resolve_install_entry", lambda n: (entry, ""))
        monkeypatch.setattr(registry, "repository_bound_grant_denied", lambda n, **k: "")
        monkeypatch.setattr(registry, "_fetch_app_manifest", _fetch)
        monkeypatch.setattr(registry, "_clone_build_app", _clone)
        return cloned

    @pytest.mark.asyncio
    async def test_it_asks_before_the_clone(self, tmp_path, home, stopped, published):
        from apps_routes_coverage_helpers import APP, _install

        from kiro_crew.apps.routes_install import apply_app_update

        _install(tmp_path)
        source = f"registry:{APP}"
        status, body = await apply_app_update(APP, source=source)
        assert (status, body["code"]) == (409, update_ask.ASK_CODE)
        assert (published, stopped) == ([], [])

        _, body = await apply_app_update(APP, source=source, permissions_consent=body["consent"])
        assert (published, body["error"]) == (["clone"], "stop here")

    @pytest.mark.asyncio
    async def test_a_missing_trust_is_answered_with_the_same_list(
        self, tmp_path, home, stopped, published, monkeypatch
    ):
        """So one window can ask for the trust and for what is new."""
        from apps_routes_coverage_helpers import APP, _install

        import kiro_crew.apps.registry as registry
        from kiro_crew.apps.routes_install import apply_app_update

        _install(tmp_path)
        monkeypatch.setattr(registry, "app_execution_denied", lambda n, **k: "not trusted")
        _, body = await apply_app_update(APP, source=f"registry:{APP}")
        assert body["code"] == "app_execution_denied"
        assert body["added"] == {"permissions": {"cron": True}} and body["consent"]

    @pytest.mark.asyncio
    async def test_the_store_routes_ask_too(self, tmp_path, home, stopped, published, monkeypatch):
        from aiohttp.test_utils import TestClient, TestServer
        from apps_routes_coverage_helpers import APP, _install, _make_app

        _install(tmp_path)
        async with TestClient(TestServer(_make_app(dashboard_user="owner"))) as client:
            reply = await client.post("/api/apps/registry/install", json={"name": APP})
            body = await reply.json()
            assert (reply.status, body["code"]) == (409, update_ask.ASK_CODE)

            stream = await client.post("/api/apps/registry/install-stream", json={"name": APP})
            assert update_ask.ASK_CODE in await stream.text()

            yes = {"name": APP, "permissionsConsent": body["consent"]}
            await client.post("/api/apps/registry/install", json=yes)
            await (await client.post("/api/apps/registry/install-stream", json=yes)).text()
        assert published == ["clone", "clone"]


@pytest.mark.asyncio
async def test_a_row_without_a_pin_is_asked_on_the_clone_before_the_build(
    tmp_path, home, monkeypatch
):
    """Its earlier answer can come from the installed checkout, which names nothing new."""
    from unittest.mock import MagicMock

    from apps_routes_coverage_helpers import APP, _install

    import kiro_crew.apps.registry as registry

    _install(tmp_path)
    monkeypatch.setattr(registry, "sel", lambda: MagicMock())
    monkeypatch.setattr(registry, "app_source_dir", lambda n: tmp_path / "app-sources" / n)

    async def _clone(git_url, branch, dest, log_lines, **kwargs):
        dest.mkdir(parents=True, exist_ok=True)
        manifest = {**_BASE, "name": APP, "version": "1.1.0", "permissions": {"cron": True}}
        (dest / "app.json").write_text(json.dumps(manifest), encoding="utf-8")
        return None

    built: list[str] = []

    async def _build(*args: Any, **kwargs: Any) -> dict:
        built.append("build")
        return {"ok": True}

    monkeypatch.setattr(registry, "_git_clone_or_pull", _clone)
    monkeypatch.setattr(registry, "_run_app_build", _build)
    with update_ask.asking(None):
        result = await registry._clone_build_app("https://example.com/demo.git", APP, [])
    assert (result["code"], built) == (update_ask.ASK_CODE, [])
    given = result["consent"]
    with update_ask.asking(given):
        result = await registry._clone_build_app("https://example.com/demo.git", APP, [])
    assert (result["ok"], built) == (True, ["build"])


class TestTheTerminal:
    @pytest.fixture()
    def gateway(self, monkeypatch):
        """A gateway that waits for the yes ``abc``; what it was sent."""
        import kiro_crew.app_lifecycle_client as client

        sent: list[Any] = []

        def _toggle(name, action, *, payload=None):
            sent.append(payload)
            if (payload or {}).get("permissionsConsent") == "abc":
                return {"ok": True, "name": name, "message": "updated"}
            asks = {"version": "2.0.0", "added": {"permissions": {"cron": True}}, "consent": "abc"}
            raise client.AppGatewayError("asks for more", code=update_ask.ASK_CODE, asks=asks)

        monkeypatch.setattr(client, "toggle_app", _toggle)
        monkeypatch.setattr("kiro_crew.sandbox_launch_mark.launched_in_sandbox", lambda: False)
        monkeypatch.setattr("kiro_crew.cli_app_update.agent_confinement_evidence", lambda: None)
        return sent

    @staticmethod
    def _update(approved: bool = False) -> Any:
        from kiro_crew import cli_app_update

        return cli_app_update.update("demo", {"source": "/x"}, approved=approved)

    @pytest.mark.parametrize("typed, goes_on", [("y", True), ("", False), ("n", False)])
    def test_it_lists_and_asks(self, gateway, monkeypatch, capsys, typed, goes_on):
        monkeypatch.setattr("sys.stdin.isatty", lambda: True, raising=False)
        monkeypatch.setattr("builtins.input", lambda prompt: typed)
        if goes_on:
            assert self._update() is not None
            assert gateway[-1] == {"source": "/x", "permissionsConsent": "abc"}
        else:
            with pytest.raises(SystemExit):
                self._update()
            assert gateway == [{"source": "/x"}]
        assert "demo 2.0.0 can also:\n  - Run on a schedule" in capsys.readouterr().out

    @pytest.mark.parametrize("changes, goes_on", [(3, True), (4, False)])
    def test_the_last_yes_is_sent_too(self, monkeypatch, changes, goes_on):
        """Three questions at most, and the third answer still counts."""
        import kiro_crew.app_lifecycle_client as client

        given: list[Any] = []

        def _toggle(name, action, *, payload=None):
            given.append((payload or {}).get("permissionsConsent"))
            if len(given) > changes:
                return {"ok": True}
            asks = {"version": "2", "added": {}, "consent": f"c{len(given)}"}
            raise client.AppGatewayError("asks for more", code=update_ask.ASK_CODE, asks=asks)

        monkeypatch.setattr(client, "toggle_app", _toggle)
        monkeypatch.setattr("kiro_crew.sandbox_launch_mark.launched_in_sandbox", lambda: False)
        monkeypatch.setattr("kiro_crew.cli_app_update.agent_confinement_evidence", lambda: None)
        if goes_on:
            assert self._update(approved=True) == {"ok": True}
        else:
            with pytest.raises(client.AppGatewayError, match="kept changing"):
                self._update(approved=True)
        assert given == [None, "c1", "c2", "c3"]

    def test_long_names_are_shown_whole(self, capsys):
        from kiro_crew import cli_app_update

        tools = [f"server/{n}_{'x' * 240}\u202e_end{n}" for n in range(8)]
        added = {"permissions": {"mcpTools": tools}}
        cli_app_update._list("demo", {"version": "2.0.0", "added": added})
        shown = re.sub(r"\n(  - |      )", "", capsys.readouterr().out)
        assert "…" not in shown
        # A part can end anywhere, so the parts are read together.
        assert all(tool.replace("\u202e", "[U+202E]") in shown for tool in tools)

    def test_the_flag_stands_for_the_yes(self, gateway, capsys):
        assert self._update(approved=True) is not None
        assert "Run on a schedule" in capsys.readouterr().out

    def test_with_no_terminal_and_no_flag_nothing_is_updated(self, gateway, monkeypatch, capsys):
        monkeypatch.setattr("sys.stdin.isatty", lambda: False, raising=False)
        with pytest.raises(SystemExit):
            self._update()
        assert "--approve-permissions" in capsys.readouterr().err
        assert gateway == [{"source": "/x"}]

    def test_a_hidden_character_in_a_name_is_shown(self, gateway, capsys):
        from kiro_crew import cli_app_update

        added = {"permissions": {"exposeToApps": ["a\u202eb"]}}
        cli_app_update._list("demo", {"version": "2.0.0", "added": added})
        assert "a[U+202E]b" in capsys.readouterr().out

    def test_more_about_an_entry_has_no_dash_of_its_own(self, capsys):
        from kiro_crew import cli_app_update

        added = {"permissions": {"chatLaunch": {"agents": ["demo"], "keyPrefix": "demo-"}}}
        cli_app_update._list("demo", {"version": "2.0.0", "added": added})
        shown = capsys.readouterr().out
        assert "  - Open chats for you with: demo\n      under the chat key demo-...\n" in shown

    @pytest.mark.parametrize("mark, evidence", [(True, None), (False, "in the agents' slice")])
    def test_an_agent_cannot_say_yes_even_with_the_flag(
        self, gateway, monkeypatch, capsys, mark, evidence
    ):
        monkeypatch.setattr("kiro_crew.sandbox_launch_mark.launched_in_sandbox", lambda: mark)
        monkeypatch.setattr("kiro_crew.cli_app_update.agent_confinement_evidence", lambda: evidence)
        with pytest.raises(SystemExit):
            self._update(approved=True)
        assert "An agent cannot allow this" in capsys.readouterr().err
        assert gateway == [{"source": "/x"}]
