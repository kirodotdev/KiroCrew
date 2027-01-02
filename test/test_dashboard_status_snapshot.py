"""Tests for DashboardState.status_snapshot() — shared status payload."""

from __future__ import annotations

import ast
import pathlib
import time
from unittest.mock import MagicMock

import file_facts
import pytest

from kiro_crew.dashboard.state import DashboardState
from kiro_crew.metrics import tool_calls
from kiro_crew.stats import Stats
from kiro_crew.testing.wait import await_until


@pytest.fixture
def state(monkeypatch, tmp_path):
    monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
    crons = MagicMock()
    crons.list_jobs.return_value = [{"id": "j1"}, {"id": "j2"}]
    lessons = MagicMock()
    lessons.load_all.return_value = [{"rule": "r1"}]
    return DashboardState(
        sessions=MagicMock(count=3),
        crons=crons,
        lessons=lessons,
        start_time=time.time() - 120,
        subagents=MagicMock(count=1),
    )


class TestStatusSnapshot:
    def test_contains_core_fields(self, state: DashboardState) -> None:
        snap = state.status_snapshot()
        assert snap["sessions"] == 3
        # cron_jobs/lessons are caller-supplied; with no args they are unknown
        # (None), never computed inline on the loop.
        assert snap["cron_jobs"] is None
        assert snap["lessons"] is None
        assert snap["subagents"] == 1
        assert snap["no_crons"] is False
        assert "uptime" in snap
        assert "start_time" in snap

    def test_no_crons_true(self, state: DashboardState) -> None:
        state.no_crons = True
        assert state.status_snapshot()["no_crons"] is True

    def test_governance_health_field_present(self, state: DashboardState) -> None:
        # the snapshot surfaces governance enforcement health.
        snap = state.status_snapshot()
        assert snap["governance"] in {"active", "degraded", "disabled", "unknown"}

    def test_no_subagents(self, state: DashboardState) -> None:
        state.subagents = None
        assert state.status_snapshot()["subagents"] == 0

    def test_slack_connected_reflects_socket_outcome(self, state: DashboardState) -> None:
        # No Slack client wired up (pure-dashboard / Slack disabled).
        assert state.slack_client is None
        assert state.status_snapshot()["slack_connected"] is False
        # Tokens were present at boot (client wired) but the socket connect
        # failed, e.g. invalid_auth or a network error. The badge must NOT show
        # green: slack_client alone only proves tokens existed, not that Socket
        # Mode came up. The bug guarded: a green "Connected"
        # over a Slack that never received an event.
        state.slack_client = MagicMock()
        state.slack_socket_connected = False
        assert state.status_snapshot()["slack_connected"] is False
        # Socket Mode actually connected this session.
        state.slack_socket_connected = True
        assert state.status_snapshot()["slack_connected"] is True

    def test_new_fields_propagate_to_all_callers(self, state: DashboardState) -> None:
        """Any field added to status_snapshot is automatically in SSE/WS/API."""
        snap = state.status_snapshot()
        # These keys must exist — if one is missing, a caller will lose it
        required = {
            "uptime",
            "start_time",
            "sessions",
            "messages",
            "cron_jobs",
            "lessons",
            "subagents",
            "update_available",
            "no_crons",
            "slack_connected",
            "branch",
            "commit",
        }
        assert required.issubset(snap.keys())

    def test_message_and_tool_call_counts_come_from_stats(self, state: DashboardState) -> None:
        """The two figures ``kirocrew status`` prints have writers: ``Stats``."""
        before = state.status_snapshot()
        Stats().inc_message_received()
        Stats().inc_message_admitted()
        tool_calls.note_tool_call_started("snap-1", kind="read", scope="status-snapshot")
        tool_calls.record_tool_call_finished("snap-1", status="completed", scope="status-snapshot")
        after = state.status_snapshot()
        assert after["messages"] - before["messages"] == 2, "one per counter"
        assert after["tool_calls"] - before.get("tool_calls", 0) == 1

    def test_includes_build_branch_and_commit(self, state: DashboardState) -> None:
        """branch/commit come from the build info resolved at construction."""
        state._build_info = ("beta-braveheart", "abc1234")
        snap = state.status_snapshot()
        assert snap["branch"] == "beta-braveheart"
        assert snap["commit"] == "abc1234"

    def test_build_fields_empty_for_non_git_install(self, state: DashboardState) -> None:
        """Toolbox/pip installs (no source tree) yield empty strings, not missing keys."""
        state._build_info = ("", "")
        snap = state.status_snapshot()
        assert snap["branch"] == ""
        assert snap["commit"] == ""

    @pytest.mark.parametrize(
        ("version", "expected"),
        [
            ("0.1.4", "stable"),
            ("0.1.4-nightly.20260807t061500", "nightly"),
            ("0.1.4-insider.2", "insider"),
            # PEP 440 spellings — what a CLI/wheel install actually reports,
            # because build-wheel.yml rewrites __version__ to the wheel version.
            ("0.1.4rc4", "insider"),
            ("0.1.4.dev20260807061500", "nightly"),
        ],
    )
    def test_ships_the_resolved_release_channel(
        self, state: DashboardState, monkeypatch, version: str, expected: str
    ) -> None:
        """The dashboard is told the LANE, not left to parse the version itself.

        The prerelease bug-report chip in the header keys off this field, so a
        wrong answer here means a nightly user silently loses their obvious way
        to report a bug — or a stable user gets an affordance implying the build
        is expected to break.
        """
        monkeypatch.setattr("kiro_crew.release_channel.__version__", version)
        assert state.status_snapshot()["release_channel"] == expected

    def test_release_channel_is_always_present(self, state: DashboardState) -> None:
        """Never omitted: the frontend must not have to distinguish absent-from-
        old-gateway from absent-because-stable within one payload version."""
        snap = state.status_snapshot()
        assert snap["release_channel"] in ("nightly", "insider", "stable")

    @pytest.mark.parametrize(
        ("stamp", "expected"),
        [("docker", "docker exec kirocrew kirocrew token"), ("wheel", ""), ("dmg", ""), ("", "")],
    )
    def test_names_the_container_sign_in_command_only_on_a_container(
        self, state: DashboardState, monkeypatch, stamp: str, expected: str
    ) -> None:
        """A container's dashboard sends the person on the host through
        ``docker exec``; every other install keeps the catalog's ``kirocrew token``.
        Read from the baked stamp, so the environment variable cannot set it."""
        monkeypatch.setattr("kiro_crew.beacon._BAKED_DISTRIBUTION", stamp)
        monkeypatch.setenv("KIROCREW_DISTRIBUTION", "docker")
        assert state.status_snapshot().get("sign_in_command") == expected

    def test_cached_overrides_skip_expensive_calls(self, state: DashboardState) -> None:
        """Caller-supplied cron_jobs/lessons pass straight through and never
        touch list_jobs()/load_all() — the counts are always caller-supplied."""
        state.crons.list_jobs.reset_mock()
        state.lessons.load_all.reset_mock()
        snap = state.status_snapshot(cron_jobs=99, lessons=42)
        assert snap["cron_jobs"] == 99
        assert snap["lessons"] == 42
        state.crons.list_jobs.assert_not_called()
        state.lessons.load_all.assert_not_called()

    def test_no_counts_emits_none_without_blocking_calls(self, state: DashboardState) -> None:
        """With no counts passed, both keys are None and neither blocking store
        is touched. Fails on the previous head, which fell back to
        ``crons.list_jobs()``/``_count_lessons()`` inline on the event loop —
        the ``no-blocking-call-on-event-loop`` freeze class this path avoids.
        """
        state.crons.list_jobs.side_effect = AssertionError("list_jobs must not run on the loop")
        state._count_lessons = MagicMock(  # type: ignore[method-assign]
            side_effect=AssertionError("_count_lessons must not run on the loop")
        )
        snap = state.status_snapshot()
        assert snap["cron_jobs"] is None
        assert snap["lessons"] is None
        state._count_lessons.assert_not_called()
        state.crons.list_jobs.assert_not_called()

    def test_update_available_passthrough(self, state: DashboardState) -> None:
        # The default is None, not False: a snapshot taken before any check has run
        # carries NO VERDICT, and defaulting to False is what let the dashboard
        # render "you're on the latest version" for a check that never happened.
        assert state.status_snapshot()["update_available"] is None
        assert state.status_snapshot(update_available=True)["update_available"] is True
        assert state.status_snapshot(update_available=False)["update_available"] is False


@file_facts.per_text
def _status_snapshot_calls(source: str) -> list[tuple[str, int, str]]:
    """``(enclosing function, line, code)`` of each ``status_snapshot(...)`` call."""
    try:
        tree = ast.parse(source)
    except SyntaxError:  # pragma: no cover - not our syntax to fix
        return []
    enclosing: dict[int, str] = {}
    for fn in ast.walk(tree):
        if isinstance(fn, (ast.FunctionDef, ast.AsyncFunctionDef)):
            for inner in ast.walk(fn):
                if isinstance(inner, ast.Call):
                    # Innermost function wins: nested defs are walked
                    # after their parent and overwrite its entry.
                    enclosing[id(inner)] = fn.name
    calls: list[tuple[str, int, str]] = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        func = node.func
        name = func.attr if isinstance(func, ast.Attribute) else getattr(func, "id", "")
        if name == "status_snapshot":
            calls.append((enclosing.get(id(node), "<module>"), node.lineno, ast.unparse(node)))
    return calls


class TestAllStatusSnapshotCallersPassTheUpdateFields:
    """The status funnel joins the update fields to the snapshot for every emitter.

    A snapshot without them shows a dark badge and hides a real update, so the sole
    funnel (``status_counts.cached_status_snapshot``) reads them itself.
    """

    def test_the_shared_reader_carries_every_update_field(self) -> None:
        from kiro_crew.dashboard.handlers.updates import status_update_fields

        assert set(status_update_fields()) == {
            "update_available",
            "update_can_apply",
            "update_check_status",
            "update_command",
            "update_latest_version",
            "update_latest_version_display",
            "update_channel",
            "update_upcoming",
            "update_channel_move_pending",
            "update_managed_by",
            "update_policy_file",
            "update_commits_ahead",
            "update_commits_behind",
            "update_can_arm",
            "update_auto_effect",
            "update_auto_manual_only",
            "update_bundled_by_app",
            "update_restart_ready",
            "update_restart_ready_version",
            "update_restart_ready_reason",
            "update_armed_version",
            "update_armed_at",
            "pending_apply_error",
            "update_last_checked_at",
            "update_check_interval_secs",
            "update_required",
            "update_min_version",
            "update_required_by_policy",
            "update_image_version",
            "update_image_command",
            "version_display",
        }

    def test_the_shared_reader_never_flattens_a_missing_verdict(self) -> None:
        from kiro_crew.dashboard.handlers import updates

        original = dict(updates._update_info)
        try:
            updates._update_info.clear()
            assert status_fields_of(updates)["update_available"] is None
            updates._update_info.update({"update_available": False})
            assert status_fields_of(updates)["update_available"] is False
        finally:
            updates._update_info.clear()
            updates._update_info.update(original)

    def test_version_display_folds_the_running_stamp_on_stable_only(self, monkeypatch) -> None:
        """The About page's version chip reads ``version_display`` — the
        RUNNING build's promoted-stamp fold. The raw ``version`` the WS frame
        appends is NOT part of this reader and stays untouched: the SPA
        compares it across pushes to force a reload over a gateway upgrade,
        and folding it would collapse two RCs of the same release into one
        string, masking the very upgrade that comparison exists to catch."""
        from kiro_crew.dashboard.handlers import updates

        original = dict(updates._update_info)
        monkeypatch.setattr(updates, "_local_version", "0.4.0rc14")
        try:
            updates._update_info.clear()
            updates._update_info.update({"channel": "stable", "latest_version": "0.5.0rc3"})
            fields = status_fields_of(updates)
            assert fields["version_display"] == "0.4.0"
            # The candidate's fold rides the same rule; its raw sibling (the
            # snooze/skip and arm key) is untouched.
            assert fields["update_latest_version_display"] == "0.5.0"
            assert fields["update_latest_version"] == "0.5.0rc3"
            updates._update_info.update({"channel": "insider"})
            fields = status_fields_of(updates)
            assert fields["version_display"] == "0.4.0rc14"
            assert fields["update_latest_version_display"] == "0.5.0rc3"
            # Channel not yet resolved (no check has run): raw, never "".
            updates._update_info.clear()
            assert status_fields_of(updates)["version_display"] == "0.4.0rc14"
        finally:
            updates._update_info.clear()
            updates._update_info.update(original)

    def test_latest_version_rides_the_hot_path_as_a_plain_string(self) -> None:
        """The popup keys its per-version snooze/skip on this field, so an
        absent value must read as "" (no candidate), never as None or a stale
        non-string the cache happened to hold."""
        from kiro_crew.dashboard.handlers import updates

        original = dict(updates._update_info)
        try:
            updates._update_info.clear()
            assert status_fields_of(updates)["update_latest_version"] == ""
            updates._update_info.update({"latest_version": "0.5.0"})
            assert status_fields_of(updates)["update_latest_version"] == "0.5.0"
        finally:
            updates._update_info.clear()
            updates._update_info.update(original)

    def test_policy_file_is_named_only_when_the_home_policy_owns_updates(
        self, monkeypatch, tmp_path
    ) -> None:
        """The About notice says "edit security_policy.json"; this field says where.
        Only the home tier's file can change the update commands, so any other
        tier, or no command provider, names nothing."""
        from types import SimpleNamespace

        from kiro_crew.dashboard.handlers import updates
        from kiro_crew.platform import context, governance

        policy = tmp_path / "security_policy.json"
        monkeypatch.setattr(governance, "_policy_home_path", lambda: policy)
        ceiling = SimpleNamespace(tier=governance.TIER_HOME)
        monkeypatch.setattr(context, "current_context", lambda: SimpleNamespace(governance=ceiling))
        original = dict(updates._update_info)
        try:
            updates._update_info.clear()
            updates._update_info.update({"managed_by": "command"})
            assert status_fields_of(updates)["update_policy_file"] == str(policy)
            ceiling.tier = governance.TIER_CENTRAL
            assert status_fields_of(updates)["update_policy_file"] == ""
            ceiling.tier = governance.TIER_HOME
            updates._update_info.update({"managed_by": ""})
            assert status_fields_of(updates)["update_policy_file"] == ""
        finally:
            updates._update_info.clear()
            updates._update_info.update(original)

    def test_snapshot_accepts_every_shared_reader_field(self) -> None:
        """Every emitter calls ``status_snapshot(**status_update_fields())``,
        so a key the reader gains that the snapshot's keyword-only signature
        lacks is not a missing feature — it is a TypeError that takes down
        /api/status, the WS status frame, and the SSE stream at once."""
        import inspect

        from kiro_crew.dashboard.handlers.updates import status_update_fields
        from kiro_crew.dashboard.state import DashboardState

        params = inspect.signature(DashboardState.status_snapshot).parameters
        missing = set(status_update_fields()) - set(params)
        assert not missing, (
            f"status_update_fields() emits {sorted(missing)} but "
            "DashboardState.status_snapshot() does not accept them — every "
            "status emitter spreads the reader into the snapshot, so this "
            "crashes all three transports"
        )

    def test_the_funnel_joins_every_update_field_into_the_snapshot(self, state, monkeypatch):
        """``cached_status_snapshot`` surfaces every ``status_update_fields`` key.

        Pins the funnel, not any caller: the reader is patched to a sentinel dict of
        the real keys and each must surface with its value.
        """
        import asyncio

        from kiro_crew.dashboard import status_counts
        from kiro_crew.dashboard.handlers.updates import status_update_fields

        sentinel = {key: f"S:{key}" for key in status_update_fields()}
        monkeypatch.setattr(
            "kiro_crew.dashboard.handlers.updates.status_update_fields",
            lambda *_next_start: dict(sentinel),
        )

        async def _run():
            return await status_counts.cached_status_snapshot(state)

        snap = asyncio.run(_run())
        for key, value in sentinel.items():
            assert snap[key] == value

    def test_every_status_snapshot_call_site_uses_the_shared_reader(self) -> None:
        """Exactly one ``status_snapshot(...)`` call exists, inside ``cached_status_snapshot``.

        Walks the AST because a per-module check misses a new emitter. A call anywhere
        else bypasses the off-loop count cache (a blocking call on the loop) or the
        shared update-fields join, so the ratchet counts calls, not filenames.
        """
        # Scoped to the dashboard package on purpose: `DashboardState.status_snapshot`
        # and its sole permitted caller (`status_counts.cached_status_snapshot`) both
        # live here, while `tunnel/manager.py` and `platform/interfaces_runtime.py` define and
        # call an UNRELATED `status_snapshot()` on a provider that a whole-tree
        # name match would flag.
        dashboard = pathlib.Path(inspect_module_root()) / "dashboard"
        funnel = ("status_counts.py", "cached_status_snapshot")
        # Every status_snapshot(...) call in the package, with the function that
        # encloses it, so the assertion below can count them and place them.
        calls = [
            (path.name, *call)
            for path in dashboard.rglob("*.py")
            if "_vendor" not in path.parts
            for call in _status_snapshot_calls(path.read_text(encoding="utf-8"))
        ]

        described = "\n  ".join(f"{f}:{ln} in {fn}: {src[:90]}" for f, fn, ln, src in calls)
        assert len(calls) == 1, (
            "exactly one status_snapshot call is permitted, inside "
            "status_counts.cached_status_snapshot; any other bypasses the off-loop "
            "count cache or the shared update reader:\n  " + described
        )
        fname, fn, _lineno, src = calls[0]
        assert (fname, fn) == funnel, (
            "the one status_snapshot call is not the funnel:\n  " + described
        )
        spreads_update_fields = any(
            kw.arg is None
            and isinstance(kw.value, ast.Call)
            and getattr(kw.value.func, "id", getattr(kw.value.func, "attr", ""))
            == "status_update_fields"
            for kw in ast.parse(src, mode="eval").body.keywords
        )
        assert spreads_update_fields, (
            "the funnel's status_snapshot call must spread status_update_fields():\n  " + described
        )


def inspect_module_root() -> str:
    """The installed package root, so the walk follows the code under test."""
    import kiro_crew

    return str(pathlib.Path(kiro_crew.__file__).parent)


def status_fields_of(updates_module) -> dict:
    return updates_module.status_update_fields()


class TestBuildInfoResolution:
    """set_build_info() is the ONLY resolver — build info is never resolved at import.

    Under systemd this module is imported before main() detects KIROCREW_PROJECT_DIR,
    so resolving at import would let lru_cache pin ("", "") for the process lifetime.
    """

    def test_setter_flows_into_new_state(self, monkeypatch, tmp_path) -> None:
        from kiro_crew.dashboard import state as state_mod

        monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
        state_mod.set_build_info(("beta-braveheart", "4f753ed0"))
        try:
            st = DashboardState(
                sessions=MagicMock(count=0),
                crons=MagicMock(),
                lessons=MagicMock(),
                start_time=time.time(),
            )
            assert st._build_info == ("beta-braveheart", "4f753ed0")
        finally:
            state_mod.set_build_info(("", ""))  # restore shared module global

    def test_default_is_empty_when_setter_never_called(self, monkeypatch, tmp_path) -> None:
        from kiro_crew.dashboard import state as state_mod

        monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
        state_mod.set_build_info(("", ""))  # simulate non-git / not-yet-resolved
        st = DashboardState(
            sessions=MagicMock(count=0),
            crons=MagicMock(),
            lessons=MagicMock(),
            start_time=time.time(),
        )
        assert st._build_info == ("", "")


class TestServedBundleId:
    """The served-bundle hash the SPA compares across status pushes.

    It is what lets a tab reload over a SAME-version rebuild (a git checkout's
    in-app update), which moves neither ``version`` nor ``commit`` — see
    ``DashboardState.served_bundle_id``.
    """

    def test_missing_bundle_reports_empty(self, tmp_path: pathlib.Path) -> None:
        # No built frontend (source tree, unit tests): empty means UNKNOWN to
        # the SPA — never a change, so no reload can fire off it.
        assert DashboardState.served_bundle_id(tmp_path / "absent.html") == ""

    def test_hashes_and_caches_by_stat(self, tmp_path: pathlib.Path) -> None:
        index = tmp_path / "index.html"
        index.write_text("<html>build-one</html>")
        first = DashboardState.served_bundle_id(index)
        assert first and len(first) == 16
        # Same stat → same id, answered from cache (idempotent read).
        assert DashboardState.served_bundle_id(index) == first

    def test_rebuild_changes_id(self, tmp_path: pathlib.Path) -> None:
        # A rebuild rewrites index.html with new hashed asset names — in
        # practice a different length and a later mtime. The cache key is
        # (mtime_ns, size), so model both moving: a same-length rewrite inside
        # one mtime tick is not a case a real `npm run build` can produce.
        import os

        index = tmp_path / "index.html"
        index.write_text("<html>build-one</html>")
        first = DashboardState.served_bundle_id(index)
        index.write_text("<html>build-two, with new hashed asset names</html>")
        st = index.stat()
        os.utime(index, ns=(st.st_atime_ns, st.st_mtime_ns + 1_000_000))
        assert DashboardState.served_bundle_id(index) != first

    def test_snapshot_carries_bundle_id(self, state: DashboardState) -> None:
        # The field rides the shared snapshot (WS push + /api/status alike);
        # in this test env there is a real built bundle or there is not — both
        # shapes are legal, but the KEY must be present so the SPA can compare.
        snap = state.status_snapshot()
        assert "bundle_id" in snap
        assert isinstance(snap["bundle_id"], str)


class TestGatewayMemoryFields:
    """`/api/status` publishes the gateway's own RSS and the session ceiling so
    `kirocrew status` can show what is bounding memory."""

    def test_fields_read_rss_and_the_configured_ceiling(self, monkeypatch) -> None:
        from kiro_crew.dashboard import handlers_system

        monkeypatch.setattr(
            handlers_system.platform_compat, "proc_rss_bytes", lambda: 321 * 1024 * 1024 + 7
        )
        cfg = MagicMock()
        cfg.session.watchdog_rss_max_mb = 1536
        monkeypatch.setattr(handlers_system.KiroCrewConfig, "load", lambda: cfg)
        assert handlers_system._gateway_memory_fields() == (321, 1536)

    def test_each_reading_degrades_alone(self, monkeypatch) -> None:
        from kiro_crew.dashboard import handlers_system

        def _boom():
            raise OSError("no procfs")

        monkeypatch.setattr(handlers_system.platform_compat, "proc_rss_bytes", _boom)
        cfg = MagicMock()
        cfg.session.watchdog_rss_max_mb = 1536
        monkeypatch.setattr(handlers_system.KiroCrewConfig, "load", lambda: cfg)
        assert handlers_system._gateway_memory_fields() == (0, 1536)

        monkeypatch.setattr(handlers_system.platform_compat, "proc_rss_bytes", lambda: 2**30)
        monkeypatch.setattr(
            handlers_system.KiroCrewConfig, "load", MagicMock(side_effect=RuntimeError)
        )
        assert handlers_system._gateway_memory_fields() == (1024, 0)

    def test_api_status_publishes_both_fields_off_loop(self) -> None:
        import inspect

        from kiro_crew.dashboard import handlers_system

        source = inspect.getsource(handlers_system.api_status)
        assert '"gateway_rss_mb": gateway_rss_mb' in source
        assert '"watchdog_rss_max_mb": watchdog_rss_max_mb' in source
        # procfs + config read: never inline on the event loop.
        assert "to_thread(_gateway_memory_fields)" in source


class TestAutoUpdateEffectOnTheStatusFrame:
    """``update_auto_effect`` is the update loop's own derivation, served cached."""

    @pytest.fixture(autouse=True)
    def _fresh(self, monkeypatch):
        from kiro_crew.dashboard.handlers import updates

        monkeypatch.setattr(updates, "_auto_effect", None)
        monkeypatch.setattr(updates, "_auto_effect_task", None)
        return updates

    def test_unknown_until_the_loop_derives_it(self, _fresh) -> None:
        from kiro_crew.platform.update_capability import AutoUpdateEffect

        assert status_fields_of(_fresh)["update_auto_effect"] == "unknown"
        _fresh.record_auto_update_effect(AutoUpdateEffect("notify", None, "why"))
        assert status_fields_of(_fresh)["update_auto_effect"] == "notify"

    @pytest.mark.parametrize(
        ("effect", "route", "manual_only"),
        [
            # `updates.unattended_apply: false`: the one notify that keeps its route.
            pytest.param("notify", "wheel", True, id="policy-keeps-the-route"),
            pytest.param("notify", None, False, id="nothing-can-install"),
            pytest.param("install", "wheel", False, id="installs"),
            pytest.param("mandatory", "git", False, id="floor"),
        ],
    )
    def test_manual_only_says_a_persons_update_still_installs(
        self, _fresh, effect, route, manual_only
    ) -> None:
        from kiro_crew.platform.update_capability import AutoUpdateEffect

        assert status_fields_of(_fresh)["update_auto_manual_only"] is False
        _fresh.record_auto_update_effect(AutoUpdateEffect(effect, route, "why"))
        fields = status_fields_of(_fresh)
        assert fields["update_auto_effect"] == effect
        assert fields["update_auto_manual_only"] is manual_only

    @pytest.mark.asyncio
    async def test_a_stale_effect_is_rederived_off_the_loop(self, _fresh, monkeypatch) -> None:
        """A branch switch or policy edit shows within one TTL, never blocking the frame."""
        from kiro_crew.platform.update_capability import AutoUpdateEffect

        _fresh.record_auto_update_effect(AutoUpdateEffect("install", "git"))
        monkeypatch.setattr(_fresh, "_AUTO_EFFECT_TTL_SECS", -1.0)
        monkeypatch.setattr(
            _fresh, "auto_update_effect", lambda: AutoUpdateEffect("notify", None, "feature")
        )

        # Served from the cache while the re-derivation runs in the background.
        assert status_fields_of(_fresh)["update_auto_effect"] == "install"
        await await_until(_fresh._auto_effect_task, what="the background re-derivation")
        monkeypatch.setattr(_fresh, "_AUTO_EFFECT_TTL_SECS", 60.0)
        assert status_fields_of(_fresh)["update_auto_effect"] == "notify"

    @pytest.mark.asyncio
    async def test_a_failing_rederivation_is_retried_once_per_ttl(self, _fresh, monkeypatch):
        from kiro_crew.platform.update_capability import AutoUpdateEffect

        _fresh.record_auto_update_effect(AutoUpdateEffect("install", "git"))
        monkeypatch.setattr(_fresh, "_AUTO_EFFECT_TTL_SECS", 60.0)
        monkeypatch.setattr(
            _fresh, "_auto_effect", (time.monotonic() - 120.0, AutoUpdateEffect("install", "git"))
        )
        calls = {"n": 0}

        def _boom():
            calls["n"] += 1
            raise RuntimeError("git wedged")

        monkeypatch.setattr(_fresh, "auto_update_effect", _boom)
        status_fields_of(_fresh)
        await await_until(_fresh._auto_effect_task, what="the failing re-derivation")
        for _ in range(5):
            assert status_fields_of(_fresh)["update_auto_effect"] == "install"
        # The failed attempt was stamped: no re-derivation on the frames after it.
        assert calls["n"] == 1

    @pytest.mark.asyncio
    async def test_no_rederivation_until_the_update_loop_armed_it(self, _fresh) -> None:
        # A process that runs no update loop (an endpoint test, a CLI) never
        # shells out to git from its status path.
        assert status_fields_of(_fresh)["update_auto_effect"] == "unknown"
        assert _fresh._auto_effect_task is None


def test_the_snapshot_says_why_the_data_home_is_not_saving(
    state: DashboardState, monkeypatch
) -> None:
    """Every status emitter carries the watchdog's cause, so the page can say that
    new messages are not being saved; None while saving works."""
    from kiro_crew.dashboard import persistence_watchdog as pw

    assert state.status_snapshot().get("data_home_not_saving", "<absent>") is None
    monkeypatch.setattr(pw, "_not_saving", "disk_full", raising=False)
    assert state.status_snapshot().get("data_home_not_saving") == "disk_full"
