"""Tests for POST /api/chat/slots/{slot}/project endpoint."""

from __future__ import annotations

import asyncio
import os
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from kiro_crew.dashboard.chat import api_chat_slot_project
from kiro_crew.dashboard.chat_handlers import probe_project_dir
from kiro_crew.dashboard.state import DashboardState, _ChatSlot
from kiro_crew.security import paths


def _make_app(state: DashboardState) -> web.Application:
    app = web.Application()
    app["state"] = state
    app.router.add_post("/api/chat/slots/{slot}/project", api_chat_slot_project)
    return app


def _mock_state(slot: _ChatSlot | None = None) -> DashboardState:
    state = MagicMock(spec=DashboardState)
    state._slots = {}
    if slot:
        state._slots[slot.key] = slot
    state.push_slots_update = MagicMock()
    state.sessions = MagicMock()
    state.sessions.reset = AsyncMock()
    state.sessions.aflush = AsyncMock()
    state.sessions.aprepare_cwd_clear = AsyncMock()
    # No live session and no in-flight reservation by default: the arm guard
    # reads both get_provider() and session_keys(), so a realistic empty
    # default keeps the "do not arm" cases honest. Tests that exercise an armed
    # path override these explicitly.
    state.sessions.get_provider = MagicMock(return_value=None)
    state.sessions.session_keys = MagicMock(return_value=frozenset())
    state.sessions.resumable_hint = MagicMock(return_value=False)
    state.file_indexes = MagicMock()
    return state


def _pin_home(monkeypatch, home) -> None:
    """``~`` expands to a drive-local test dir on every host, Windows included."""
    drive, tail = os.path.splitdrive(str(home))
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    monkeypatch.setenv("HOMEDRIVE", drive)
    monkeypatch.setenv("HOMEPATH", tail)


class TestChatSlotProject:
    @pytest.mark.asyncio
    async def test_set_project(self, tmp_path):
        slot = _ChatSlot("test")
        state = _mock_state(slot)
        with patch("kiro_crew.dashboard.chat_handlers._save_recent_project"):
            async with TestClient(TestServer(_make_app(state))) as client:
                resp = await client.post(
                    "/api/chat/slots/test/project",
                    json={"project": str(tmp_path)},
                )
                assert resp.status == 200
                data = await resp.json()
                assert data["ok"] is True
                assert data["project"] == str(tmp_path)
                assert slot.project == str(tmp_path)
                # A person's pick, which a Bot worker then keeps.
                assert slot._project_picked is True

    @pytest.mark.asyncio
    async def test_picking_the_folder_the_slot_already_has_is_a_pick(self, tmp_path):
        slot = _ChatSlot("test")
        slot.project = str(tmp_path)
        slot._dirty = False
        state = _mock_state(slot)
        with patch("kiro_crew.dashboard.chat_handlers._save_recent_project"):
            async with TestClient(TestServer(_make_app(state))) as client:
                resp = await client.post(
                    "/api/chat/slots/test/project",
                    json={"project": str(tmp_path)},
                )
                assert resp.status == 200
                assert (slot.project, slot._project_picked) == (str(tmp_path), True)
                assert slot._dirty is True

    @pytest.mark.asyncio
    async def test_a_folder_moved_during_the_save_is_not_marked_picked(self, tmp_path):
        """An unlocked write (the set_project tool) during the await is not a pick."""
        slot = _ChatSlot("test")
        state = _mock_state(slot)
        other = str(tmp_path / "other")

        def moved(_project):
            slot.project = other

        with patch("kiro_crew.dashboard.chat_handlers._save_recent_project", side_effect=moved):
            async with TestClient(TestServer(_make_app(state))) as client:
                resp = await client.post(
                    "/api/chat/slots/test/project",
                    json={"project": str(tmp_path)},
                )
                assert resp.status == 200
                assert (slot.project, slot._project_picked) == (other, False)

    @pytest.mark.asyncio
    async def test_an_app_resending_the_folder_keeps_the_persons_pick(self, tmp_path):
        slot = _ChatSlot("test")
        slot.project = str(tmp_path)
        slot._project_picked = True
        state = _mock_state(slot)

        @web.middleware
        async def as_app(request, handler):
            request["app"] = "design-tweak"
            return await handler(request)

        app = _make_app(state)
        app.middlewares.append(as_app)
        with (
            patch("kiro_crew.dashboard.chat_handlers._save_recent_project"),
            patch("kiro_crew.dashboard.chat_handlers.deny_app_slot_access", return_value=None),
            patch("kiro_crew.dashboard.chat_handlers._app_cancel_denied", return_value=None),
        ):
            async with TestClient(TestServer(app)) as client:
                resp = await client.post(
                    "/api/chat/slots/test/project",
                    json={"project": str(tmp_path)},
                )
                assert resp.status == 200
                assert (slot.project, slot._project_picked) == (str(tmp_path), True)

    @pytest.mark.asyncio
    async def test_clear_project(self, tmp_path):
        slot = _ChatSlot("test")
        slot.project = str(tmp_path)
        slot._project_picked = True
        state = _mock_state(slot)
        async with TestClient(TestServer(_make_app(state))) as client:
            resp = await client.post(
                "/api/chat/slots/test/project",
                json={"project": ""},
            )
            assert resp.status == 200
            assert slot.project == ""
            assert slot._project_picked is False

    @pytest.mark.asyncio
    async def test_a_folder_whose_lookup_fails_returns_400(self, monkeypatch):
        slot = _ChatSlot("test")
        real = os.path.realpath

        def _fails_for_the_pick(path, *args, **kwargs):
            if path == "proj":
                raise FileNotFoundError(2, "No such file or directory")
            return real(path, *args, **kwargs)

        async with TestClient(TestServer(_make_app(_mock_state(slot)))) as client:
            with monkeypatch.context() as mp:
                mp.setattr(os.path, "realpath", _fails_for_the_pick)
                resp = await client.post("/api/chat/slots/test/project", json={"project": "proj"})
            assert resp.status == 400
            assert await resp.json() == {"error": "Not a directory", "code": "not_a_directory"}
        assert slot.project == ""

    def test_probe_project_dir_oserror_from_realpath_is_not_a_directory(self, monkeypatch, caplog):
        """An unreachable share can raise OSError from realpath (WinError 64)."""
        raw = r"\\wsl$\NoSuchDistro\p"
        real = os.path.realpath

        def _fails_for_the_wsl_path(path, *args, **kwargs):
            if "NoSuchDistro" in str(path):
                raise OSError(64, "The specified network name is no longer available")
            return real(path, *args, **kwargs)

        monkeypatch.setattr(os.path, "realpath", _fails_for_the_wsl_path)
        with caplog.at_level("WARNING"):
            assert probe_project_dir(raw) is None
        assert "A project folder could not be looked up" in caplog.text

    def test_probe_project_dir_oserror_from_isdir_is_not_a_directory(self, monkeypatch, caplog):
        def _isdir_fails(_path):
            raise OSError(64, "The specified network name is no longer available")

        monkeypatch.setattr(os.path, "isdir", _isdir_fails)
        with caplog.at_level("WARNING"):
            assert probe_project_dir("/tmp") is None
        assert "A project folder could not be looked up" in caplog.text

    def test_probe_project_dir_keeps_directory_and_missing_results(self, tmp_path):
        present = probe_project_dir(str(tmp_path))
        assert present == (os.path.realpath(tmp_path), True, False)
        missing = str(tmp_path / "missing")
        probed_missing = probe_project_dir(missing)
        assert probed_missing is not None
        resolved, is_dir, sensitive = probed_missing
        assert resolved == os.path.realpath(missing)
        assert is_dir is False
        assert sensitive is False

    @pytest.mark.asyncio
    async def test_a_wsl_path_whose_realpath_raises_oserror_returns_400(self, monkeypatch):
        slot = _ChatSlot("test")
        real = os.path.realpath
        project = r"\\wsl$\NoSuchDistro\p"

        def _fails_for_the_wsl_path(path, *args, **kwargs):
            if "NoSuchDistro" in str(path):
                raise OSError(64, "The specified network name is no longer available")
            return real(path, *args, **kwargs)

        async with TestClient(TestServer(_make_app(_mock_state(slot)))) as client:
            with monkeypatch.context() as mp:
                mp.setattr(os.path, "realpath", _fails_for_the_wsl_path)
                resp = await client.post("/api/chat/slots/test/project", json={"project": project})
            assert resp.status == 400
            assert await resp.json() == {"error": "Not a directory", "code": "not_a_directory"}
        assert slot.project == ""

    @pytest.mark.asyncio
    async def test_nonexistent_dir_returns_400(self):
        slot = _ChatSlot("test")
        state = _mock_state(slot)
        async with TestClient(TestServer(_make_app(state))) as client:
            resp = await client.post(
                "/api/chat/slots/test/project",
                json={"project": "/nonexistent_xyz_123"},
            )
            assert resp.status == 400

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "project, os_name, refused",
        [
            ("//server/share/proj", "nt", True),
            ("/\\server\\share\\proj", "nt", True),
            ("\\\\server\\share\\proj", "nt", True),
            # realpath normalizes these to "\??\UNC\server\share\proj" before opening.
            ("/??/UNC/server/share/proj", "nt", True),
            ("\\.\\??\\UNC\\server\\share\\proj", "nt", True),
            ("C:\\Work\\proj", "nt", False),
            ("C:/Work/proj", "nt", False),
            ("~/proj", "nt", False),
            # A WSL distro is served by this machine, not a remote host.
            ("\\\\wsl.localhost\\Ubuntu\\home\\u\\p", "nt", False),
            ("\\\\wsl$\\Ubuntu\\p", "nt", False),
            # POSIX reads a doubled leading slash as a local path.
            ("//tmp/proj", "posix", False),
        ],
    )
    async def test_share_root_refused_before_any_resolve(
        self, project, os_name, refused, monkeypatch, tmp_path
    ):
        """On Windows a share spelling is refused before anything resolves it;
        a local root still reaches the resolver."""
        touched: list[str] = []

        def _record(p, *a, **k):
            touched.append(str(p))
            return "/nonexistent_xyz_123"

        # On a POSIX host a patched os.name makes pathlib use Windows rules, which
        # cannot resolve the gateway's own trusted roots; no share is trusted or mapped.
        monkeypatch.setattr("kiro_crew.hooks.unc_probe_allowed", lambda raw: False)
        monkeypatch.setattr("kiro_crew.hooks._mapped_shares", frozenset)
        # Inside WSL the route adds a Linux-spelling hint to "Not a directory".
        monkeypatch.setattr("kiro_crew.dashboard.chat_folders_paths.is_wsl", lambda: False)
        audit = MagicMock()
        monkeypatch.setattr("kiro_crew.dashboard.chat_handlers.sel", lambda: audit)
        _pin_home(monkeypatch, tmp_path)
        slot = _ChatSlot("test")
        state = _mock_state(slot)
        async with TestClient(TestServer(_make_app(state))) as client:
            with monkeypatch.context() as mp:
                mp.setattr(os.path, "realpath", _record)
                mp.setattr(os, "name", os_name)
                resp = await client.post("/api/chat/slots/test/project", json={"project": project})
            data = await resp.json()
        assert resp.status == 400
        if refused:
            assert data["error"] == "Project must be a local directory, not a network share"
            assert data["code"] == "unc_path_refused"
            # Only share resolves count: the fixture's own home may resolve too.
            assert [p for p in touched if "server" in p] == []
        else:
            assert data["error"] == "Not a directory"
            assert os.path.expanduser(project) in touched
        calls = audit.log_api_access.call_args_list
        rows = [(c.kwargs["outcome"], c.kwargs["error"]) for c in calls]
        assert rows == ([("denied", "network share")] if refused else [])
        assert slot.project == ""

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "project, refused",
        [
            ("\\\\nas\\team\\proj", False),
            ("\\\\?\\UNC\\nas\\team\\proj", False),
            ("//nas/team/proj", False),
            ("/\\nas\\team\\proj", False),
            # Another share of the mapped host, and another host.
            ("\\\\nas\\other\\proj", True),
            ("//server/team/proj", True),
            ("\\\\?\\UNC\\server\\team", True),
        ],
    )
    async def test_mapped_drive_share_reaches_the_resolver(
        self, project, refused, monkeypatch, tmp_path
    ):
        """A share a drive letter is mapped to is judged like a local root; any
        other share is still refused before anything resolves it."""
        from kiro_crew import hooks

        touched: list[str] = []

        def _record(p, *a, **k):
            touched.append(str(p))
            return "/nonexistent_xyz_123"

        monkeypatch.setattr("kiro_crew.hooks.unc_probe_allowed", lambda raw: False)
        mapped = frozenset({hooks._share_of("\\\\nas\\team")})
        monkeypatch.setattr(hooks, "_mapped_shares", lambda: mapped)
        audit = MagicMock()
        monkeypatch.setattr("kiro_crew.dashboard.chat_handlers.sel", lambda: audit)
        _pin_home(monkeypatch, tmp_path)
        slot = _ChatSlot("test")
        state = _mock_state(slot)
        async with TestClient(TestServer(_make_app(state))) as client:
            with monkeypatch.context() as mp:
                mp.setattr(os.path, "realpath", _record)
                mp.setattr(os, "name", "nt")
                resp = await client.post("/api/chat/slots/test/project", json={"project": project})
            data = await resp.json()
        assert resp.status == 400
        if refused:
            assert data["code"] == "unc_path_refused"
            assert [p for p in touched if p[:2] in ("//", "\\\\", "/\\")] == []
        else:
            assert data["error"] == "Not a directory"
            assert project in touched
        calls = audit.log_api_access.call_args_list
        rows = [(c.kwargs["outcome"], c.kwargs["error"]) for c in calls]
        assert rows == ([("denied", "network share")] if refused else [])
        assert slot.project == ""

    @pytest.mark.asyncio
    async def test_sensitive_path_returns_403(self):
        # The crew home is a per-test tmp dir here; ``diag`` is on its fence.
        fenced = os.path.join(os.environ["KIROCREW_HOME"], "diag")
        os.makedirs(fenced, exist_ok=True)
        slot = _ChatSlot("test")
        state = _mock_state(slot)
        async with TestClient(TestServer(_make_app(state))) as client:
            resp = await client.post(
                "/api/chat/slots/test/project",
                json={"project": fenced},
            )
            assert resp.status == 403
            assert slot.project != os.path.realpath(fenced)

    @pytest.mark.asyncio
    async def test_a_stall_cooldown_does_not_refuse_a_healthy_folder(self, tmp_path):
        """A resolver stall over the folder's prefix is not a sensitive match."""
        project = tmp_path / "proj"
        project.mkdir()
        paths._mark_stalled(paths._stall_prefix(str(project)), 2.0)
        slot = _ChatSlot("test")
        state = _mock_state(slot)
        with patch("kiro_crew.dashboard.chat_handlers._save_recent_project"):
            async with TestClient(TestServer(_make_app(state))) as client:
                resp = await client.post(
                    "/api/chat/slots/test/project",
                    json={"project": str(project)},
                )
                assert resp.status == 200
                assert slot.project == os.path.realpath(project)

    @pytest.mark.asyncio
    async def test_data_home_overlap_returns_actionable_400(self, tmp_path, monkeypatch):
        """Pre-flight: a workspace containing the voice runtime is refused
        at the endpoint with the actionable message, before any session spawn."""
        import kiro_crew.sandbox as sandbox_mod

        # The pre-flight is darwin-gated to match the spawn-time guards it
        # mirrors, so pin the platform for the refusal path.
        monkeypatch.setattr(sandbox_mod.sys, "platform", "darwin")
        runtime = tmp_path / "data" / "run" / "voice-runtime"
        runtime.mkdir(parents=True)
        monkeypatch.setattr(
            sandbox_mod,
            "_voice_runtime_sandbox_paths",
            lambda: (str(runtime),),
        )
        # The guard is the kiro-cli sandbox's, so judge this slot on that backend.
        import kiro_crew.dashboard.chat_handlers as chat_handlers_mod
        from kiro_crew.agent_sdk.backends import ACP_BACKEND_KIRO

        monkeypatch.setattr(
            chat_handlers_mod,
            "_configured_backend_for_slot",
            AsyncMock(return_value=ACP_BACKEND_KIRO),
        )
        slot = _ChatSlot("test")
        state = _mock_state(slot)
        async with TestClient(TestServer(_make_app(state))) as client:
            resp = await client.post(
                "/api/chat/slots/test/project",
                json={"project": str(tmp_path)},
            )
            assert resp.status == 400
            data = await resp.json()
            assert data["code"] == "workspace_overlaps_data_home"
            assert "protected voice runtime" in data["error"]
            # The guard message embeds paths with !r, so on Windows the
            # backslashes are repr-escaped — assert the repr form, which is the
            # exact token the formatter emits on every platform.
            assert repr(str(runtime)) in data["error"]
            assert "Pick a project subdirectory" in data["error"]
            assert slot.project != str(tmp_path)

    @pytest.mark.asyncio
    async def test_data_home_overlap_allowed_on_the_claude_backend(self, tmp_path, monkeypatch):
        """A Claude chat's launch never runs the voice-runtime guard (it guards
        kiro-cli's internal sandbox only), so the pre-flight must not refuse the
        folder either: ``~`` contains the data home, and the launch accepts it."""
        import kiro_crew.dashboard.chat_handlers as chat_handlers_mod
        import kiro_crew.sandbox as sandbox_mod
        from kiro_crew.agent_sdk.backends import ACP_BACKEND_CLAUDE

        monkeypatch.setattr(sandbox_mod.sys, "platform", "darwin")
        runtime = tmp_path / "data" / "run" / "voice-runtime"
        runtime.mkdir(parents=True)
        monkeypatch.setattr(sandbox_mod, "_voice_runtime_sandbox_paths", lambda: (str(runtime),))
        monkeypatch.setattr(
            chat_handlers_mod,
            "_configured_backend_for_slot",
            AsyncMock(return_value=ACP_BACKEND_CLAUDE),
        )
        slot = _ChatSlot("test")
        state = _mock_state(slot)
        async with TestClient(TestServer(_make_app(state))) as client:
            resp = await client.post(
                "/api/chat/slots/test/project", json={"project": str(tmp_path)}
            )
            assert resp.status == 200
            assert slot.project == str(tmp_path.resolve())

    @pytest.mark.asyncio
    async def test_data_home_overlap_refused_on_a_bot_dm_routed_to_kiro(
        self, tmp_path, monkeypatch
    ):
        """A Bot DM with no pick of its own launches on ``agent.member_acp_backend``,
        not on ``agent.acp_backend``: judged by the member-aware gate, a Kiro-routed
        Bot DM on a Claude-default install is still refused at the moment of choice."""
        import kiro_crew.sandbox as sandbox_mod
        from kiro_crew.agent_sdk.backends import ACP_BACKEND_CLAUDE, ACP_BACKEND_KIRO
        from kiro_crew.config import KiroCrewConfig

        monkeypatch.setattr(sandbox_mod.sys, "platform", "darwin")
        runtime = tmp_path / "data" / "run" / "voice-runtime"
        runtime.mkdir(parents=True)
        monkeypatch.setattr(sandbox_mod, "_voice_runtime_sandbox_paths", lambda: (str(runtime),))
        cfg = KiroCrewConfig()
        cfg.agent.acp_backend = ACP_BACKEND_CLAUDE
        cfg.agent.member_acp_backend = ACP_BACKEND_KIRO
        monkeypatch.setattr(KiroCrewConfig, "load", classmethod(lambda cls, *a, **k: cfg))
        slot = _ChatSlot("member-greeter")
        state = _mock_state(slot)
        async with TestClient(TestServer(_make_app(state))) as client:
            resp = await client.post(
                "/api/chat/slots/member-greeter/project", json={"project": str(tmp_path)}
            )
            assert resp.status == 400
            assert (await resp.json())["code"] == "workspace_overlaps_data_home"
            assert slot.project != str(tmp_path.resolve())

    @pytest.mark.asyncio
    async def test_can_change_mid_session(self, tmp_path):
        """Unlike workspace, project can be changed after messages are sent."""
        slot = _ChatSlot("test")
        slot.total_messages = 5
        state = _mock_state(slot)
        with patch("kiro_crew.dashboard.chat_handlers._save_recent_project"):
            async with TestClient(TestServer(_make_app(state))) as client:
                resp = await client.post(
                    "/api/chat/slots/test/project",
                    json={"project": str(tmp_path)},
                )
                assert resp.status == 200
                assert slot.project == str(tmp_path)

    @pytest.mark.asyncio
    async def test_slot_not_found(self):
        state = _mock_state()
        async with TestClient(TestServer(_make_app(state))) as client:
            resp = await client.post(
                "/api/chat/slots/missing/project",
                json={"project": "/tmp"},
            )
            assert resp.status == 404

    @pytest.mark.asyncio
    async def test_change_defers_session_reset(self, tmp_path):
        """Endpoint sets the deferred-reset flag instead of resetting inline,
        because an inline reset would killpg the MCP-core child that called it.
        chat_runner consumes the flag so the next message picks up the new CWD.

        A session is registered under the slot's key, so the reset is owed:
        get_or_create would otherwise reuse that stale-CWD session for a turn."""
        slot = _ChatSlot("test")
        state = _mock_state(slot)
        # A live session under the slot's key — it carries the old CWD, so the
        # reset must arm.
        state.sessions.get_provider = MagicMock(return_value=object())
        with patch("kiro_crew.dashboard.chat_handlers._save_recent_project"):
            async with TestClient(TestServer(_make_app(state))) as client:
                resp = await client.post(
                    "/api/chat/slots/test/project",
                    json={"project": str(tmp_path)},
                )
                assert resp.status == 200
        # Reset is deferred — endpoint must NOT call it inline.
        state.sessions.reset.assert_not_awaited()
        # Flag is set on the slot so chat_runner can consume it at the turn boundary.
        assert slot._pending_reset_history_key == "dashboard:test"

    @pytest.mark.asyncio
    async def test_change_with_no_live_session_does_not_arm_reset(self, tmp_path):
        """With no session and no eager spawn, a project change must NOT arm the reset.

        get_or_create cold-starts at the new project, so a reset would only cost a
        replay that drops turn 1's tool results. Same guard as api_chat_slot_model.
        """
        slot = _ChatSlot("test")
        state = _mock_state(slot)
        # No session registered under the slot's key.
        state.sessions.get_provider = MagicMock(return_value=None)
        # Eager spawn disabled in tests (live.snapshot() is None), so
        # schedule_eager_spawn returns None and no spawn is in flight.
        with patch("kiro_crew.dashboard.chat_handlers._save_recent_project"):
            async with TestClient(TestServer(_make_app(state))) as client:
                resp = await client.post(
                    "/api/chat/slots/test/project",
                    json={"project": str(tmp_path)},
                )
                assert resp.status == 200
                assert slot.project == str(tmp_path)
        # No teardown, and critically no armed flag to tear down the cold start.
        state.sessions.reset.assert_not_awaited()
        assert slot._pending_reset_history_key is None

    @pytest.mark.asyncio
    async def test_change_with_only_scheduled_eager_spawn_does_not_arm_reset(self, tmp_path):
        """A freshly scheduled eager spawn must NOT by itself arm the reset.

        Scheduling cancels any prior eager task, so the spawn roots at the NEW project.
        """
        slot = _ChatSlot("test")
        state = _mock_state(slot)
        state.sessions.get_provider = MagicMock(return_value=None)
        pending = asyncio.Future()  # a task that is not done()
        with (
            patch("kiro_crew.dashboard.chat_handlers._save_recent_project"),
            patch(
                "kiro_crew.dashboard.chat_handlers.schedule_eager_spawn",
                return_value=pending,
            ),
        ):
            async with TestClient(TestServer(_make_app(state))) as client:
                resp = await client.post(
                    "/api/chat/slots/test/project",
                    json={"project": str(tmp_path)},
                )
                assert resp.status == 200
        state.sessions.reset.assert_not_awaited()
        assert slot._pending_reset_history_key is None
        pending.cancel()

    @pytest.mark.asyncio
    async def test_change_with_turn_in_flight_arms_reset(self, tmp_path):
        """A running turn arms the reset: its get_or_create captured the old project.

        get_provider cannot see that session until provider.start() returns, and no
        eager spawn runs during a turn, so only slot.running keeps the reset owed.
        """
        slot = _ChatSlot("test")
        state = _mock_state(slot)
        state.sessions.get_provider = MagicMock(return_value=None)
        # Admission reserved for an in-flight turn: slot.running is True with no
        # registered provider and no eager spawn.
        slot._turn_admission_reserved = True
        with (
            patch("kiro_crew.dashboard.chat_handlers._save_recent_project"),
            patch(
                "kiro_crew.dashboard.chat_handlers.schedule_eager_spawn",
                return_value=None,
            ),
        ):
            async with TestClient(TestServer(_make_app(state))) as client:
                resp = await client.post(
                    "/api/chat/slots/test/project",
                    json={"project": str(tmp_path)},
                )
                assert resp.status == 200
        state.sessions.reset.assert_not_awaited()
        assert slot._pending_reset_history_key == "dashboard:test"

    @pytest.mark.asyncio
    async def test_change_with_cold_start_reserved_under_key_arms_reset(self, tmp_path):
        """A cold start reserved under the slot's key arms the reset.

        A channel-linked turn passes no cwd and roots at the old one; only
        session_keys() shows its reservation.
        """
        slot = _ChatSlot("test")
        state = _mock_state(slot)
        state.sessions.get_provider = MagicMock(return_value=None)
        # No turn on THIS slot (slot.running is False), but a cold start is
        # reserved under the key — session_keys() includes reservations.
        state.sessions.session_keys = MagicMock(return_value=frozenset({"dashboard:test"}))
        with (
            patch("kiro_crew.dashboard.chat_handlers._save_recent_project"),
            patch(
                "kiro_crew.dashboard.chat_handlers.schedule_eager_spawn",
                return_value=None,
            ),
        ):
            async with TestClient(TestServer(_make_app(state))) as client:
                resp = await client.post(
                    "/api/chat/slots/test/project",
                    json={"project": str(tmp_path)},
                )
                assert resp.status == 200
        state.sessions.reset.assert_not_awaited()
        assert slot._pending_reset_history_key == "dashboard:test"

    @pytest.mark.asyncio
    async def test_change_with_resumable_but_not_live_session_arms_reset(self, tmp_path):
        """A resumable on-disk entry with nothing live or reserved arms the reset.

        The next channel turn would resume it in the old cwd; resumable_hint() reports it.
        """
        slot = _ChatSlot("test")
        state = _mock_state(slot)
        state.sessions.get_provider = MagicMock(return_value=None)
        state.sessions.session_keys = MagicMock(return_value=frozenset())
        # Idle-reaped / restart-lost: resumable on disk, nothing live.
        state.sessions.resumable_hint = MagicMock(return_value=True)
        with (
            patch("kiro_crew.dashboard.chat_handlers._save_recent_project"),
            patch(
                "kiro_crew.dashboard.chat_handlers.schedule_eager_spawn",
                return_value=None,
            ),
        ):
            async with TestClient(TestServer(_make_app(state))) as client:
                resp = await client.post(
                    "/api/chat/slots/test/project",
                    json={"project": str(tmp_path)},
                )
                assert resp.status == 200
        state.sessions.reset.assert_not_awaited()
        assert slot._pending_reset_history_key == "dashboard:test"

    @pytest.mark.asyncio
    async def test_unchanged_does_not_set_pending_reset(self, tmp_path):
        """No-op when project doesn't change: no inline reset and no flag set."""
        slot = _ChatSlot("test")
        slot.project = str(tmp_path)
        state = _mock_state(slot)
        with patch("kiro_crew.dashboard.chat_handlers._save_recent_project"):
            async with TestClient(TestServer(_make_app(state))) as client:
                resp = await client.post(
                    "/api/chat/slots/test/project",
                    json={"project": str(tmp_path)},
                )
                assert resp.status == 200
        state.sessions.reset.assert_not_awaited()
        assert slot._pending_reset_history_key is None

    @pytest.mark.asyncio
    async def test_pick_waits_for_a_preparing_turn(self, tmp_path):
        """A pick that lands while a turn is preparing must not move the
        binding that turn captured. The turn's dispatch holds
        ``slot_switch_session_lock`` from its binding capture to its session
        registration; the route takes the same lock, so the write waits until
        the turn has registered instead of failing it with "conversation
        binding changed during preparation"."""
        import asyncio

        from kiro_crew.llm_helpers import slot_switch_session_lock
        from kiro_crew.testing.wait import until_parked

        slot = _ChatSlot("test")
        slot.project = "/start-of-turn"
        state = _mock_state(slot)
        # The preparing turn registers its old-CWD session before the parked
        # pick resumes, so by the time the arm guard runs the key is live and
        # the reset is owed.
        state.sessions.get_provider = MagicMock(return_value=object())
        dispatch_lock = slot_switch_session_lock("dashboard:test")
        with (
            patch("kiro_crew.dashboard.chat_handlers._save_recent_project"),
            patch("kiro_crew.dashboard.chat_handlers.schedule_eager_spawn"),
        ):
            async with TestClient(TestServer(_make_app(state))) as client:
                # Stand in for a turn that has captured its binding and is
                # still registering its session.
                await dispatch_lock.acquire()
                try:
                    pick = asyncio.create_task(
                        client.post(
                            "/api/chat/slots/test/project",
                            json={"project": str(tmp_path)},
                        )
                    )
                    # Barrier before the absence assertions: the request is
                    # observed parked on the session lock, so the negatives
                    # cannot pass merely because it has not run yet.
                    await until_parked(dispatch_lock, timeout=10)
                    assert not pick.done()
                    assert slot.project == "/start-of-turn"
                    assert slot._pending_reset_history_key is None
                finally:
                    dispatch_lock.release()
                resp = await asyncio.wait_for(pick, timeout=30)
                assert resp.status == 200
        assert slot.project == str(tmp_path)
        assert slot._pending_reset_history_key == "dashboard:test"


class TestFolderProjectDirOverlapPreflight:
    """The folder ``project_dir`` write path is the third
    user-driven project chokepoint — it must refuse a data-home overlap at the
    moment of choice with the SAME message as the endpoint and set_project.
    The check lives in ``_folder_project_overlap_denied`` (run off-loop
    by the create/update handlers), NOT in ``_validate_project_dir``, which the
    slot-create read path re-runs against stored values."""

    def _pin_runtime(self, tmp_path, monkeypatch):
        import kiro_crew.sandbox as sandbox_mod

        monkeypatch.setattr(sandbox_mod.sys, "platform", "darwin")
        runtime = tmp_path / "data" / "run" / "voice-runtime"
        runtime.mkdir(parents=True)
        monkeypatch.setattr(
            sandbox_mod,
            "_voice_runtime_sandbox_paths",
            lambda: (str(runtime),),
        )
        return runtime

    def test_folder_overlap_denied_with_guard_message(self, tmp_path, monkeypatch):
        from kiro_crew.dashboard.chat_folders import _folder_project_overlap_denied

        runtime = self._pin_runtime(tmp_path, monkeypatch)
        err = _folder_project_overlap_denied(str(tmp_path))
        assert err is not None
        # Byte-identical family: same formatter as endpoint + spawn guard.
        assert "protected voice runtime" in err
        assert repr(str(runtime)) in err
        assert "Pick a project subdirectory" in err

    def test_folder_overlap_check_accepts_non_overlapping_dir(self, tmp_path, monkeypatch):
        from kiro_crew.dashboard.chat_folders import _folder_project_overlap_denied

        self._pin_runtime(tmp_path, monkeypatch)
        clean = tmp_path / "clean"
        clean.mkdir()
        assert _folder_project_overlap_denied(str(clean)) is None
