"""Tests for the ``set_project`` MCP tool and its strict identity resolver.

Two layers are under test:

1. ``_resolve_session_key_strict`` — refuses PID-walked identities so a
   subagent cannot silently mutate its parent slot's project. This resolver
   still exists (other call sites use it) and its guarantees are unchanged.
2. The stateless ``set_project`` path. ``_call_tool_inner`` does not resolve
   session identity or POST to the gateway: it VALIDATES its input
   and returns a session directive (see ``kiro_crew.session_directive``). The
   session-aware consumer applies it via
   ``kiro_crew.dashboard.session_directive_apply.apply_session_directive``,
   which is exercised directly here against a fake slot + state.
"""

from __future__ import annotations

import os
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from kiro_crew import mcp_core, session_directive
from kiro_crew.dashboard.session_directive_apply import apply_session_directive

# ───────────────────────────── _resolve_session_key_strict ─────────────────


class TestResolveSessionKeyStrict:
    """Strict resolver: the ``KIROCREW_SESSION_KEY`` env var, or the direct
    ``KIROCREW_HOST_PID`` -> ``session_pid_<pid>.txt`` lookup — the latter
    ONLY when the gateway-written HMAC sidecar verifies. The /proc ancestor
    WALK the lenient resolver uses is dropped, and an unsigned or forged
    file is refused."""

    def _signed_env(self, monkeypatch, tmp_path, pid: str, session_key: str):
        """Simulate the sandbox: env key stripped, HOST_PID set, and a
        gateway-published (signed) mapping on disk."""
        from kiro_crew import session_pid_sig

        monkeypatch.delenv("KIROCREW_SESSION_KEY", raising=False)
        monkeypatch.setenv("KIROCREW_HOST_PID", pid)
        (tmp_path / "sel_hmac.key").write_bytes(b"k" * 32)
        with patch.object(session_pid_sig, "config_dir", return_value=tmp_path), \
             patch.object(
                 session_pid_sig,
                 "sel_hmac_key_path",
                 return_value=tmp_path / "sel_hmac.key",
             ):
            session_pid_sig.publish_session_pid(int(pid), session_key)

    def test_env_var_used(self, monkeypatch):
        monkeypatch.setenv("KIROCREW_SESSION_KEY", "dashboard:slot-B")
        assert mcp_core._resolve_session_key_strict() == "dashboard:slot-B"

    def test_returns_empty_when_only_pid_walk_would_match(self, monkeypatch):
        """Lenient resolver would walk /proc and find a session_pid_*.txt;
        strict returns "" so the caller can refuse."""
        monkeypatch.delenv("KIROCREW_SESSION_KEY", raising=False)
        monkeypatch.delenv("KIROCREW_HOST_PID", raising=False)
        assert mcp_core._resolve_session_key_strict() == ""

    def test_env_var_wins_over_host_pid(self, monkeypatch, tmp_path):
        """When both identities are present the env var is authoritative."""
        from kiro_crew import session_pid_sig

        self._signed_env(monkeypatch, tmp_path, "4242", "dashboard:file-slot")
        monkeypatch.setenv("KIROCREW_SESSION_KEY", "dashboard:env-slot")
        with patch.object(session_pid_sig, "config_dir", return_value=tmp_path), \
             patch.object(
                 session_pid_sig,
                 "sel_hmac_key_path",
                 return_value=tmp_path / "sel_hmac.key",
             ):
            assert mcp_core._resolve_session_key_strict() == "dashboard:env-slot"

    def test_signed_host_pid_mapping_accepted(self, monkeypatch, tmp_path):
        """Sandboxed session: env key stripped, launcher-declared HOST_PID
        maps to a gateway-published signed mapping — accepted."""
        from kiro_crew import session_pid_sig

        self._signed_env(
            monkeypatch, tmp_path, "4242", "dashboard:chat-32-1784855955"
        )
        with patch.object(session_pid_sig, "config_dir", return_value=tmp_path), \
             patch.object(
                 session_pid_sig,
                 "sel_hmac_key_path",
                 return_value=tmp_path / "sel_hmac.key",
             ):
            assert (
                mcp_core._resolve_session_key_strict()
                == "dashboard:chat-32-1784855955"
            )

    def test_unsigned_host_pid_file_refused(self, monkeypatch, tmp_path):
        """FORGERY: an agent writes a bare session_pid_<pid>.txt pointing at
        another slot's key. Without the HMAC sidecar (which requires the
        SEL key) the strict resolver must refuse."""
        from kiro_crew import session_pid_sig

        monkeypatch.delenv("KIROCREW_SESSION_KEY", raising=False)
        monkeypatch.setenv("KIROCREW_HOST_PID", "4242")
        (tmp_path / "sel_hmac.key").write_bytes(b"k" * 32)
        (tmp_path / "session_pid_4242.txt").write_text(
            "dashboard:victim-slot", encoding="utf-8"
        )
        with patch.object(session_pid_sig, "config_dir", return_value=tmp_path), \
             patch.object(
                 session_pid_sig,
                 "sel_hmac_key_path",
                 return_value=tmp_path / "sel_hmac.key",
             ):
            assert mcp_core._resolve_session_key_strict() == ""

    def test_replayed_sidecar_for_other_pid_refused(self, monkeypatch, tmp_path):
        """REPLAY: a subagent copies the parent's .txt/.sig pair under its own
        pid. The pid is bound into the MAC, so verification must fail."""
        from kiro_crew import session_pid_sig

        (tmp_path / "sel_hmac.key").write_bytes(b"k" * 32)
        with patch.object(session_pid_sig, "config_dir", return_value=tmp_path), \
             patch.object(
                 session_pid_sig,
                 "sel_hmac_key_path",
                 return_value=tmp_path / "sel_hmac.key",
             ):
            # Gateway legitimately publishes the PARENT's mapping (pid 1000).
            session_pid_sig.publish_session_pid(1000, "dashboard:parent-slot")
        # Subagent (host pid 2000) replays the parent's pair under its own pid.
        for ext in ("txt", "sig"):
            (tmp_path / f"session_pid_2000.{ext}").write_text(
                (tmp_path / f"session_pid_1000.{ext}").read_text(encoding="utf-8"),
                encoding="utf-8",
            )
        monkeypatch.delenv("KIROCREW_SESSION_KEY", raising=False)
        monkeypatch.setenv("KIROCREW_HOST_PID", "2000")
        with patch.object(session_pid_sig, "config_dir", return_value=tmp_path), \
             patch.object(
                 session_pid_sig,
                 "sel_hmac_key_path",
                 return_value=tmp_path / "sel_hmac.key",
             ):
            assert mcp_core._resolve_session_key_strict() == ""

    @pytest.mark.parametrize(
        "host_pid",
        [
            # A subagent sandbox exports its own HOST_PID, but the gateway never
            # writes a session_pid file for it: strict must refuse, not walk.
            pytest.param("5555", id="host-pid-without-file-returns-empty"),
            # A malformed HOST_PID (path traversal, garbage) never reaches the
            # filesystem lookup.
            pytest.param("../../etc/passwd", id="non-numeric-host-pid-ignored"),
        ],
    )
    def test_unpublished_host_pid_resolves_to_no_key(self, monkeypatch, tmp_path, host_pid):
        from kiro_crew import session_pid_sig

        monkeypatch.delenv("KIROCREW_SESSION_KEY", raising=False)
        monkeypatch.setenv("KIROCREW_HOST_PID", host_pid)
        with patch.object(session_pid_sig, "config_dir", return_value=tmp_path), \
             patch.object(
                 session_pid_sig,
                 "sel_hmac_key_path",
                 return_value=tmp_path / "sel_hmac.key",
             ):
            assert mcp_core._resolve_session_key_strict() == ""

    def test_verifier_failure_returns_empty(self, monkeypatch):
        """Any error inside verification fails closed to ''."""
        from kiro_crew import session_pid_sig

        monkeypatch.delenv("KIROCREW_SESSION_KEY", raising=False)
        monkeypatch.setenv("KIROCREW_HOST_PID", "4242")
        with patch.object(
            session_pid_sig, "verify_session_pid", side_effect=OSError("boom")
        ):
            assert mcp_core._resolve_session_key_strict() == ""


# ───────────────────────────── set_project tool ─────────────────────────────


class TestSetProjectTool:
    """The stateless ``set_project`` dispatch branch in ``_call_tool_inner``.

    The tool validates its input and returns a session DIRECTIVE — it does not
    resolve session identity, refuse non-dashboard sessions, or POST to the
    gateway. Validation still runs at the boundary, so
    malformed input is rejected before a directive is ever produced."""

    def test_returns_directive_with_validated_payload(self):
        result = mcp_core._call_tool_inner("set_project", {"path": "/tmp/foo"})
        assert session_directive.decode(result, "set_project") == {
            "project": "/tmp/foo",
            "clear": False,
        }

    def test_empty_path_without_clear_rejected(self):
        from kiro_crew.validation import ValidationError

        with pytest.raises(ValidationError, match="required.*clear=true"):
            mcp_core._call_tool_inner("set_project", {"path": ""})

    def test_non_string_path_raises_validation_error(self):
        from kiro_crew.validation import ValidationError

        with pytest.raises(ValidationError):
            mcp_core._call_tool_inner("set_project", {"path": 123})

    def test_set_project_listed_in_tools(self):
        names = [t["name"] for t in mcp_core._list_tools()]
        assert "set_project" in names
        descriptor = next(t for t in mcp_core._list_tools() if t["name"] == "set_project")
        schema = descriptor["inputSchema"]
        assert schema["type"] == "object"
        assert "path" in schema["properties"]
        assert schema["properties"]["path"]["type"] == "string"
        assert schema["required"] == ["path"]

    def test_guidance_names_worktrees_and_the_peer_refusal(self):
        """Agents create worktrees and never retarget, so the tool
        description and the bundled system prompt both name `git worktree add`
        as a trigger. The refusals are HOW rules and live on the tool
        description only: headless callers are rejected and a peer-sent turn
        is refused (the gate admits only a person's turn, not just "not
        headless"). The prompt line keeps the trigger alone."""
        from pathlib import Path

        descriptor = next(t for t in mcp_core._list_tools() if t["name"] == "set_project")
        description = descriptor["description"]
        assert "git worktree add" in description
        assert "headless callers" in description
        assert "A turn another session sent (for example via session_send) is refused" in (
            description
        )

        prompt = (Path(mcp_core.__file__).parent / "config" / "prompt.md").read_text(
            encoding="utf-8"
        )
        line = next(ln for ln in prompt.splitlines() if ln.startswith("- `set_project`:"))
        assert "git worktree add" in line
        assert "refused" not in line

    @pytest.mark.asyncio
    async def test_gateway_replays_set_project_in_a_thread(self, monkeypatch):
        """The replay's share check reads the mapped-drive table, so the gateway runs it
        off its loop, and the placement it looked up first still answers the guard."""
        import threading

        from aiohttp import web

        from kiro_crew import session_environment
        from kiro_crew.dashboard.handlers.sessions import api_session_directive

        store = MagicMock()
        store.resolve.return_value = "remote-env"
        monkeypatch.setattr(session_environment, "_choices", lambda: store)
        seen = []

        def _replay(tool, raw_args, session_key):
            seen.append(
                (threading.current_thread(), session_environment.session_runs_remotely(session_key))
            )
            return None

        monkeypatch.setattr(mcp_core, "derive_directive", _replay)
        req = MagicMock(spec=web.Request)
        req.headers = {"X-Session-Key": "dashboard:slot-a"}
        req.can_read_body = True
        req.json = AsyncMock(return_value={"tool": "set_project", "raw_args": {"path": "/x"}})
        req.app = {"state": MagicMock()}
        req.get = {"internal_auth": True, "peer_verified": True}.get
        resp = await api_session_directive(req)
        assert resp.status == 400  # the stub derived nothing
        assert [remote for _, remote in seen] == [True]
        assert seen[0][0] is not threading.current_thread()
        # Read once, by the route: the replay's guard got the answer it was handed.
        assert store.resolve.call_count == 1


# ───────────────────── set_project absolute-path shape gate ─────────────────


class TestSetProjectAbsolutePathShapes:
    """The shape gate admits POSIX and plain Windows drive roots, nothing more."""

    @pytest.mark.parametrize(
        "path",
        [
            # POSIX, including a body colon the root-prefix match does not police.
            "/tmp/foo",
            "/",
            "/home/u/my-project",
            "/home/u/proj:v2",
            # Drive root: both separators, either letter case.
            r"C:\Work\my-project",
            "C:/Work/my-project",
            r"c:\work",
            "z:/work",
            "Z:\\",
        ],
    )
    def test_absolute_path_accepted(self, path):
        result = mcp_core._call_tool_inner("set_project", {"path": path})
        assert session_directive.decode(result, "set_project") == {
            "project": path,
            "clear": False,
        }

    @pytest.mark.parametrize(
        "path",
        [
            # Relative.
            "foo",
            "foo/bar",
            "./x",
            "../x",
            # Drive-RELATIVE: no separator, so it names C:'s current directory.
            "C:foo",
            r"C:..\x",
            # Not a root prefix at all.
            "C:",
            "C",
            ":",
            # A backslash-spelled share root; resolving one contacts the host.
            r"\\server\share\proj",
            "\\\\",
            r"\x",
            # Every backslash-spelled extended-length root, drive included: the
            # fence's candidate forms do not fold a `\\?\` prefix away.
            "\\\\?\\D:\\",
            "\\\\?\\D:\\Work",
            "\\\\?\\UNC\\server\\share",
            "\\\\?\\GLOBALROOT\\Device\\X",
            "\\\\?\\Volume{12345678-1234-1234-1234-123456789abc}\\",
            "\\\\?\\",
            "\\\\?\\D",
            "\\\\?\\D:",
            # ``~`` is not expanded at this layer, so it is not a root here.
            "~/x",
            "~",
        ],
    )
    def test_non_absolute_path_still_rejected(self, path):
        from kiro_crew.validation import ValidationError

        with pytest.raises(ValidationError, match="invalid format"):
            mcp_core._call_tool_inner("set_project", {"path": path})

    @pytest.mark.parametrize(
        "path",
        [
            "//server/share/proj",
            "/\\server\\share\\proj",
            # realpath normalizes these to "\??\UNC\server\share\proj" before opening.
            "/??/UNC/server/share/proj",
            "/./??/UNC/server/share/proj",
            "/../??/UNC/server/share/proj",
        ],
    )
    def test_share_root_refused_on_windows(self, path, monkeypatch):
        from kiro_crew.validation import ValidationError

        # On a POSIX host a patched os.name makes pathlib use Windows rules, which
        # cannot resolve the gateway's own trusted roots; no share is trusted or mapped.
        monkeypatch.setattr("kiro_crew.hooks.unc_probe_allowed", lambda raw: False)
        monkeypatch.setattr("kiro_crew.hooks._mapped_shares", frozenset)
        monkeypatch.setattr(os, "name", "nt")
        with pytest.raises(ValidationError, match="network share"):
            mcp_core._call_tool_inner("set_project", {"path": path})

    @pytest.mark.parametrize(
        "raw, refused",
        [
            ("\\\\wsl.localhost\\Ubuntu\\p", False),
            ("\\\\WSL$\\Ubuntu", False),
            ("//wsl$/Ubuntu/p", False),
            # No distro, or a host that only starts with the WSL name.
            ("\\\\wsl.localhost\\", True),
            ("\\\\wsl$\\..\\x", True),
            ("\\\\wsl.localhost.example\\Ubuntu", True),
            ("\\\\server\\share", True),
        ],
    )
    def test_only_a_wsl_distro_root_is_kept(self, raw, refused, monkeypatch):
        from kiro_crew import hooks

        monkeypatch.setattr("kiro_crew.hooks.unc_probe_allowed", lambda raw: False)
        monkeypatch.setattr("kiro_crew.hooks._mapped_shares", frozenset)
        monkeypatch.setattr(os, "name", "nt")
        assert hooks.unc_root_refused(raw) is refused

    def test_wsl_root_admitted_on_windows(self, monkeypatch):
        monkeypatch.setattr("kiro_crew.hooks.unc_probe_allowed", lambda raw: False)
        monkeypatch.setattr(os, "name", "nt")
        root = "//wsl.localhost/Ubuntu/p"
        result = mcp_core._call_tool_inner("set_project", {"path": root})
        assert session_directive.decode(result, "set_project")["project"] == root

    @pytest.mark.parametrize(
        "raw, refused",
        [
            ("\\\\nas\\team\\proj", False),
            ("//NAS/Team/proj", False),
            ("/\\nas\\team", False),
            ("\\\\?\\UNC\\nas\\team\\proj", False),
            # Another share of the mapped host, and another host.
            ("\\\\nas\\other\\proj", True),
            ("//server/team/proj", True),
            ("\\\\?\\UNC\\server\\team", True),
        ],
    )
    def test_a_mapped_drive_share_is_kept(self, raw, refused, monkeypatch):
        from kiro_crew import hooks

        monkeypatch.setattr("kiro_crew.hooks.unc_probe_allowed", lambda raw: False)
        _map_drive_to(monkeypatch, "\\\\nas\\team")
        monkeypatch.setattr(os, "name", "nt")
        assert hooks.unc_root_refused(raw) is refused

    def test_a_share_with_no_share_name_matches_no_mapping(self, monkeypatch):
        """A drive mapped to a name with no ``\\\\server\\share`` of its own admits nothing."""
        from kiro_crew import hooks

        monkeypatch.setattr("kiro_crew.hooks.unc_probe_allowed", lambda raw: False)
        monkeypatch.setattr(hooks, "_mapped_shares", lambda: frozenset({""}))
        monkeypatch.setattr(os, "name", "nt")
        assert hooks.unc_root_refused("\\??\\UNC\\server\\team\\proj") is True

    @pytest.mark.parametrize("path", ["//nas/team/proj", "/\\nas\\team\\proj"])
    def test_mapped_drive_share_admitted_on_windows(self, path, monkeypatch):
        monkeypatch.setattr("kiro_crew.hooks.unc_probe_allowed", lambda raw: False)
        _map_drive_to(monkeypatch, "\\\\nas\\team")
        monkeypatch.setattr(os, "name", "nt")
        result = mcp_core._call_tool_inner("set_project", {"path": path})
        assert session_directive.decode(result, "set_project")["project"] == path

    @pytest.mark.parametrize("path", ["//tmp/x", "/\\tmp\\x"])
    def test_doubled_slash_root_admitted_on_posix(self, path, monkeypatch):
        monkeypatch.setattr(os, "name", "posix")
        result = mcp_core._call_tool_inner("set_project", {"path": path})
        assert session_directive.decode(result, "set_project")["project"] == path

    def test_project_line_shape_round_trips(self):
        """A path shaped like the one a session's own ``[PROJECT]`` line carries."""
        reported = r"C:\Work"
        result = mcp_core._call_tool_inner("set_project", {"path": reported})
        assert session_directive.decode(result, "set_project")["project"] == reported

    def test_clear_still_skips_the_shape_gate(self):
        """An empty path with ``clear`` set bypasses the pattern check."""
        result = mcp_core._call_tool_inner("set_project", {"path": "", "clear": True})
        assert session_directive.decode(result, "set_project") == {
            "project": "",
            "clear": True,
        }


# ─────────────────────────── set_project applier ────────────────────────────


class _FakeSlot:
    """Minimal slot: the applier only touches ``key``, ``project`` and
    ``_pending_reset_history_key``."""

    def __init__(self, key: str = "dashboard:test-slot", project: str = ""):
        self.key = key
        self.project = project
        self._pending_reset_history_key = None


class _FakeState:
    """Minimal state: the applier calls ``push_slots_update`` and, on a clear, drops the
    session's stored cwd."""

    def __init__(self):
        self.pushes = 0
        self.sessions = MagicMock()
        self.sessions.aprepare_cwd_clear = AsyncMock()
        self.sessions.aflush = AsyncMock()

    def push_slots_update(self) -> None:
        self.pushes += 1


#: Every share spelling a Windows host would contact: both separator styles,
#: mixed, and the device / extended-length namespaces.
_SHARE_ROOTS = [
    "//server/share/proj",
    "/\\server\\share\\proj",
    "\\\\server\\share\\proj",
    "\\/server/share/proj",
    "\\\\.\\pipe\\x",
    "\\\\?\\UNC\\server\\share",
]


def _share_touches(touched: list[str]) -> list[str]:
    """The recorded resolves that name a share: the fixture's own home resolves are not."""
    return [
        p for p in touched if "server" in p or "pipe" in p or p[:2] in ("//", "\\\\", "/\\", "\\/")
    ]


def _pin_home(monkeypatch, home) -> None:
    """``~`` expands to a drive-local test dir on every host, Windows included."""
    drive, tail = os.path.splitdrive(str(home))
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    monkeypatch.setenv("HOMEDRIVE", drive)
    monkeypatch.setenv("HOMEPATH", tail)


def _map_drive_to(monkeypatch, share: str) -> None:
    """A drive letter of this logon session is mapped to *share*, and no other."""
    from kiro_crew import hooks

    mapped = frozenset({hooks._share_of(share)})
    monkeypatch.setattr(hooks, "_mapped_shares", lambda: mapped)


def _admit_after_the_share_rule(monkeypatch) -> list[str]:
    """Every check after the share rule admits the path; realpath is recorded.

    The spawn backend is stubbed too: under a patched ``os.name`` the config load
    behind it builds a ``WindowsPath``, which a POSIX host cannot instantiate.
    """
    touched = _record_fs(monkeypatch)
    monkeypatch.setattr(os.path, "isdir", lambda p: True)
    monkeypatch.setattr("kiro_crew.security.sensitive_path_refusal", lambda *a, **k: None)
    monkeypatch.setattr("kiro_crew.sandbox.voice_runtime_workspace_conflict", lambda *a, **k: None)
    monkeypatch.setattr(
        "kiro_crew.dashboard.chat_handlers._configured_backend_for_slot",
        AsyncMock(return_value=None),
    )
    monkeypatch.setattr("kiro_crew.dashboard.chat_handlers._save_recent_project", lambda rp: None)
    return touched


def _record_fs(monkeypatch) -> list[str]:
    """Replace ``realpath`` with a recorder that answers its input unchanged."""
    touched: list[str] = []

    def _record(p, *a, **k):
        touched.append(str(p))
        return str(p)

    monkeypatch.setattr(os.path, "realpath", _record)
    return touched


class TestSetProjectApplier:
    """The session-aware consumer applies the directive to ITS OWN slot via
    ``apply_session_directive`` — no HTTP, no identity resolution."""

    @pytest.mark.asyncio
    async def test_sets_project_realpath_and_flags_history_reset(self, tmp_path):
        slot = _FakeSlot(project="")
        state = _FakeState()
        target = str(tmp_path)
        result = await apply_session_directive(
            state,
            slot,
            slot.key,
            "set_project",
            {"project": target, "clear": False},
            producer_is_user_facing=True,
        )
        assert slot.project == os.path.realpath(target)
        assert slot._pending_reset_history_key is not None
        assert state.pushes == 1
        assert "Project set to" in result

    @pytest.mark.asyncio
    async def test_sensitive_path_denied_without_mutating_slot(self, tmp_path, monkeypatch):
        slot = _FakeSlot(project="/existing/project")
        state = _FakeState()
        # _set_project imports sensitive_path_refusal lazily from kiro_crew.security,
        # so patch it on the source module.
        monkeypatch.setattr(
            "kiro_crew.security.sensitive_path_refusal", lambda *a, **k: "Blocked: x"
        )
        result = await apply_session_directive(
            state,
            slot,
            slot.key,
            "set_project",
            {"project": str(tmp_path), "clear": False},
            producer_is_user_facing=True,
        )
        assert "access denied" in result.lower()
        # Load-bearing: the slot was NOT repointed to the sensitive path.
        assert slot.project == "/existing/project"

    @pytest.mark.asyncio
    async def test_a_resolver_stall_is_refused_with_the_stall_wording(self, tmp_path, monkeypatch):
        from kiro_crew import security

        def stalled(*args, **kwargs):
            raise security.PathResolutionStalled("/x", "/x")

        slot = _FakeSlot(project="/existing/project")
        monkeypatch.setattr(security.paths, "_path_in_home_dirs", stalled)
        result = await apply_session_directive(
            _FakeState(),
            slot,
            slot.key,
            "set_project",
            {"project": str(tmp_path), "clear": False},
            producer_is_user_facing=True,
        )
        assert security.is_unverifiable_path_refusal(result.removeprefix("Error: "))
        assert "sensitive path)" not in result
        assert slot.project == "/existing/project"

    @pytest.mark.asyncio
    async def test_data_home_overlap_refused_without_mutating_slot(self, tmp_path, monkeypatch):
        """Pre-flight on the directive path: set_project routes here
        in-process (never through the HTTP endpoint), so the overlap check
        must also live here or the refusal regresses to spawn time on every
        channel surface. The patch targets the source module because
        _set_project imports it lazily from kiro_crew.sandbox."""
        slot = _FakeSlot(project="/existing/project")
        state = _FakeState()
        monkeypatch.setattr(
            "kiro_crew.sandbox.voice_runtime_workspace_conflict",
            lambda *a, **k: "macOS agent workspace overlaps the protected voice runtime",
        )
        result = await apply_session_directive(
            state,
            slot,
            slot.key,
            "set_project",
            {"project": str(tmp_path), "clear": False},
            producer_is_user_facing=True,
        )
        assert result.startswith("Error:")
        assert "voice runtime" in result
        # Load-bearing: the slot was NOT repointed to the overlapping path.
        assert slot.project == "/existing/project"

    @pytest.mark.asyncio
    @pytest.mark.parametrize("project", _SHARE_ROOTS)
    async def test_share_root_refused_on_windows_before_any_resolve(
        self, project, monkeypatch, sel_spy
    ):
        """On Windows every share spelling is refused on the text alone: nothing
        resolves or stats it, the slot keeps its project, and it audits denied."""
        touched = _record_fs(monkeypatch)
        # On a POSIX host a patched os.name makes pathlib use Windows rules, which
        # cannot resolve the gateway's own trusted roots; no share is trusted or mapped.
        monkeypatch.setattr("kiro_crew.hooks.unc_probe_allowed", lambda raw: False)
        monkeypatch.setattr("kiro_crew.hooks._mapped_shares", frozenset)
        monkeypatch.setattr(os, "name", "nt")
        slot = _FakeSlot(project="/existing/project")
        result = await apply_session_directive(
            _FakeState(),
            slot,
            slot.key,
            "set_project",
            {"project": project, "clear": False},
            producer_is_user_facing=True,
        )
        assert result == "Error: the project must be a local directory, not a network share."
        assert _share_touches(touched) == []
        assert slot.project == "/existing/project"
        assert [c["outcome"] for c in sel_spy.calls] == ["denied"]

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "project",
        [
            "C:\\Work\\proj",
            "C:/Work/proj",
            "~/proj",
            "\\\\wsl.localhost\\Ubuntu\\home\\u\\p",
            "\\\\wsl$\\Ubuntu\\p",
        ],
    )
    async def test_local_root_still_applies_on_windows(
        self, project, monkeypatch, tmp_path, sel_spy
    ):
        """A drive root, a ``~`` root and a WSL distro root reach the resolver and
        apply as before."""
        _pin_home(monkeypatch, tmp_path)
        monkeypatch.setattr("kiro_crew.hooks.unc_probe_allowed", lambda raw: False)
        touched = _admit_after_the_share_rule(monkeypatch)
        expanded = os.path.expanduser(project)
        monkeypatch.setattr(os, "name", "nt")
        slot = _FakeSlot(project="")
        result = await apply_session_directive(
            _FakeState(),
            slot,
            slot.key,
            "set_project",
            {"project": project, "clear": False},
            producer_is_user_facing=True,
        )
        assert "Project set to" in result
        assert slot.project == expanded
        assert expanded in touched

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "project",
        [
            "\\\\nas\\team\\proj",
            "//nas/team/proj",
            "/\\nas\\team\\proj",
            "\\\\?\\UNC\\nas\\team\\proj",
        ],
    )
    async def test_mapped_drive_share_applies_on_windows(self, project, monkeypatch, sel_spy):
        """A share a drive letter is mapped to reaches the resolver and applies."""
        monkeypatch.setattr("kiro_crew.hooks.unc_probe_allowed", lambda raw: False)
        _map_drive_to(monkeypatch, "\\\\nas\\team")
        touched = _admit_after_the_share_rule(monkeypatch)
        monkeypatch.setattr(os, "name", "nt")
        slot = _FakeSlot(project="")
        result = await apply_session_directive(
            _FakeState(),
            slot,
            slot.key,
            "set_project",
            {"project": project, "clear": False},
            producer_is_user_facing=True,
        )
        assert "Project set to" in result
        assert slot.project == project
        assert project in touched

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "project",
        [
            "\\\\nas\\other\\proj",
            "//server/team/proj",
            "/\\server\\team\\proj",
            "\\\\?\\UNC\\server\\team",
        ],
    )
    async def test_unmapped_share_refused_beside_a_mapped_drive(
        self, project, monkeypatch, sel_spy
    ):
        """A mapped drive keeps only its own share: any other is refused unresolved."""
        touched = _record_fs(monkeypatch)
        monkeypatch.setattr("kiro_crew.hooks.unc_probe_allowed", lambda raw: False)
        _map_drive_to(monkeypatch, "\\\\nas\\team")
        monkeypatch.setattr(os, "name", "nt")
        slot = _FakeSlot(project="/existing/project")
        result = await apply_session_directive(
            _FakeState(),
            slot,
            slot.key,
            "set_project",
            {"project": project, "clear": False},
            producer_is_user_facing=True,
        )
        assert result == "Error: the project must be a local directory, not a network share."
        assert _share_touches(touched) == []
        assert slot.project == "/existing/project"
        assert [c["outcome"] for c in sel_spy.calls] == ["denied"]

    @pytest.mark.asyncio
    @pytest.mark.skipif(os.name == "nt", reason="a doubled leading slash is a share on Windows")
    async def test_doubled_slash_is_a_local_path_on_posix(self, monkeypatch, sel_spy):
        """POSIX reads ``//tmp/x`` as a local path, so the share rule leaves it alone."""
        touched = _record_fs(monkeypatch)
        monkeypatch.setattr(os, "name", "posix")
        monkeypatch.setattr(os.path, "isdir", lambda p: False)
        slot = _FakeSlot(project="/existing/project")
        result = await apply_session_directive(
            _FakeState(),
            slot,
            slot.key,
            "set_project",
            {"project": "//tmp/x", "clear": False},
            producer_is_user_facing=True,
        )
        assert "network share" not in result
        assert "//tmp/x" in touched

    @pytest.mark.asyncio
    async def test_clear_empties_project(self, tmp_path):
        slot = _FakeSlot(project=str(tmp_path))
        state = _FakeState()
        result = await apply_session_directive(
            state,
            slot,
            slot.key,
            "set_project",
            {"project": "", "clear": True},
            producer_is_user_facing=True,
        )
        assert slot.project == ""
        assert "cleared" in result.lower()


# ────────────────── applier SEL audit + fail-soft ──────────────────


class _SelSpy:
    """Captures every ``log_tool_invocation`` the applier's ``_audit`` emits."""

    def __init__(self) -> None:
        self.calls: list[dict] = []

    def log_tool_invocation(self, **kw: object) -> None:
        self.calls.append(kw)


@pytest.fixture()
def sel_spy(monkeypatch):
    """Replace the SEL singleton so directive audits are captured, not written.

    ``_audit`` does ``from kiro_crew.sel import sel; sel().log_tool_invocation``,
    so patching the factory on the source module intercepts every path."""
    spy = _SelSpy()
    monkeypatch.setattr("kiro_crew.sel.sel", lambda: spy)
    return spy


class TestApplierAuditAndFailSoft:
    """Every ``apply_session_directive`` path emits exactly one SEL event and
    NEVER raises into the turn loop (#755 backend-security-controls)."""

    @pytest.mark.asyncio
    async def test_success_emits_one_mcp_directive_event(self, tmp_path, monkeypatch, sel_spy):
        """A valid set_project audits source='mcp-directive', the tool name, and
        outcome='success' — and the recent-projects offload actually fires."""
        monkeypatch.setattr("kiro_crew.security.sensitive_path_refusal", lambda *a, **k: None)
        saved: list[str] = []
        monkeypatch.setattr(
            "kiro_crew.dashboard.chat_handlers._save_recent_project",
            lambda rp: saved.append(rp),
        )
        slot = _FakeSlot(project="")
        state = _FakeState()
        result = await apply_session_directive(
            state, slot, "dashboard:chat-1", "set_project",
            {"project": str(tmp_path), "clear": False},
            producer_is_user_facing=True,
        )
        assert "Project set to" in result
        assert len(sel_spy.calls) == 1
        call = sel_spy.calls[0]
        assert call["session_key"] == "dashboard:chat-1"
        assert call["source"] == "mcp-directive"
        assert call["tool_name"] == "set_project"
        assert call["outcome"] == "success"
        # The to_thread offload of the recent-projects write happened.
        assert saved == [os.path.realpath(str(tmp_path))]

    @pytest.mark.asyncio
    async def test_denied_path_audits_denied_and_returns_error(self, tmp_path, monkeypatch, sel_spy):
        """A sensitive-path block raises ``_DirectiveDenied`` internally; the
        wrapper audits outcome='denied' and returns the fixed error string."""
        monkeypatch.setattr("kiro_crew.security.sensitive_path_refusal", lambda *a, **k: "Blocked: x")
        slot = _FakeSlot(project="/existing")
        state = _FakeState()
        result = await apply_session_directive(
            state, slot, "dashboard:chat-1", "set_project",
            {"project": str(tmp_path), "clear": False},
            producer_is_user_facing=True,
        )
        assert result == "Error: access denied (sensitive path)."
        assert [c["outcome"] for c in sel_spy.calls] == ["denied"]
        assert sel_spy.calls[0]["tool_name"] == "set_project"
        # The slot was not repointed to the sensitive path.
        assert slot.project == "/existing"

    @pytest.mark.asyncio
    async def test_unknown_kind_audits_error(self, sel_spy):
        """An unrecognized directive kind returns a readable error and audits
        outcome='error' (never raises)."""
        slot = _FakeSlot()
        state = _FakeState()
        result = await apply_session_directive(
            state, slot, "dashboard:chat-1", "not_a_real_directive", {}
        )
        assert "unknown session directive" in result
        assert [c["outcome"] for c in sel_spy.calls] == ["error"]
        assert sel_spy.calls[0]["tool_name"] == "not_a_real_directive"

    @pytest.mark.asyncio
    async def test_internal_exception_is_caught_and_audited(self, monkeypatch, sel_spy):
        """An applier that raises internally is caught: returns a string starting
        'Error applying', audits outcome='error', and does NOT propagate."""
        def _boom() -> object:
            raise RuntimeError("autonudge exploded")

        # _monitor_start does `from kiro_crew.autonudge import get_instance`
        # then calls it first — patch the source symbol so it raises.
        monkeypatch.setattr("kiro_crew.autonudge.get_instance", _boom)
        slot = _FakeSlot()
        state = _FakeState()
        result = await apply_session_directive(
            state, slot, "dashboard:chat-1", "monitor_start", {"message": "x"}
        )
        assert result.startswith("Error applying monitor_start")
        assert [c["outcome"] for c in sel_spy.calls] == ["error"]
        assert sel_spy.calls[0]["tool_name"] == "monitor_start"

    @pytest.mark.asyncio
    async def test_sensitive_path_denied_without_filesystem_probe(self, monkeypatch, sel_spy):
        """A sensitive path is refused BEFORE it is resolved/stat'ed, so a
        nonexistent sensitive path cannot be probed via the not-a-directory
        error. Still audited denied, and never leaks the isdir outcome."""
        monkeypatch.setattr("kiro_crew.security.sensitive_path_refusal", lambda *a, **k: "Blocked: x")
        probed: list[str] = []

        def _no_stat(p):
            probed.append(p)
            return False

        monkeypatch.setattr("os.path.isdir", _no_stat)
        slot = _FakeSlot(project="/existing")
        state = _FakeState()
        result = await apply_session_directive(
            state, slot, "dashboard:chat-1", "set_project",
            {"project": "~/.aws/definitely-not-there", "clear": False},
            producer_is_user_facing=True,
        )
        assert result == "Error: access denied (sensitive path)."
        assert probed == [], f"sensitive path was stat'ed before the deny gate: {probed!r}"
        assert [c["outcome"] for c in sel_spy.calls] == ["denied"]
        assert slot.project == "/existing"

    @pytest.mark.asyncio
    @pytest.mark.parametrize("kind", ["suggest_followup"])
    @pytest.mark.parametrize("session_key", ["cron:job-abc", "slack:C123.456", "sub:agent-1", ""])
    async def test_slot_targeting_directives_are_dashboard_only(
        self, kind, session_key, tmp_path, monkeypatch, sel_spy
    ):
        """These two act on a dashboard SLOT card and require a connected
        dashboard tab. A cron / Slack / sub-agent caller should not get a card."""
        monkeypatch.setattr("kiro_crew.security.sensitive_path_refusal", lambda *a, **k: None)
        slot = _FakeSlot(project="/original")
        state = _FakeState()
        args = {
            "suggest_followup": {"items": [{"title": "t", "prompt": "p"}]},
            "ask_question": {"questions": [{"question": "q", "options": [{"label": "a"}]}]},
        }[kind]
        result = await apply_session_directive(state, slot, session_key, kind, args)
        assert "only works from a dashboard chat session" in result
        assert [c["outcome"] for c in sel_spy.calls] == ["denied"]
        # No effect landed on the slot.
        assert slot.project == "/original"

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "session_key", ["telegram:kirocrew:direct:123:gen1", "slack:C123.456", "discord:guild1:chan2"]
    )
    async def test_set_project_works_on_channel_sessions(
        self, session_key, tmp_path, monkeypatch, sel_spy
    ):
        """set_project should apply its CWD effect on any user-facing surface
        (Telegram, Slack, Discord) — not just dashboard. Only suggest_followup
        and ask_question are dashboard-only (they render UI cards)."""
        monkeypatch.setattr("kiro_crew.security.sensitive_path_refusal", lambda *a, **k: None)
        slot = _FakeSlot(project="/original")
        state = _FakeState()
        result = await apply_session_directive(
            state, slot, session_key, "set_project",
            {"project": str(tmp_path), "clear": False},
            producer_is_user_facing=True,
        )
        assert "Project set to" in result
        assert slot.project == str(tmp_path)
        # The history-reset flag is load-bearing: it is what cold-starts the
        # retargeted transcript. With ``linked_session_key`` unset it derives
        # from the ``_history_key_for(slot.key)`` fallback branch of
        # ``effective_session_key`` — the slot's own key (already
        # ``dashboard:``-prefixed, so the helper is identity here). A
        # channel-LINKED slot derives its linked channel key instead.
        assert slot._pending_reset_history_key == slot.key
        assert [c["outcome"] for c in sel_spy.calls] == ["success"]

    @pytest.mark.asyncio
    async def test_set_project_rejects_automation_using_user_destination_key(
        self, tmp_path, monkeypatch, sel_spy
    ):
        """A cron/sub-agent turn borrows its destination slot and session key;
        producer provenance must still prevent it from retargeting that slot."""
        monkeypatch.setattr("kiro_crew.security.sensitive_path_refusal", lambda *a, **k: None)
        slot = _FakeSlot(project="/original")
        result = await apply_session_directive(
            _FakeState(),
            slot,
            "slack:C123.456",
            "set_project",
            {"project": str(tmp_path), "clear": False},
            producer_is_user_facing=False,
        )
        assert "Error" in result and "user-facing" in result
        assert slot.project == "/original"
        assert [call["outcome"] for call in sel_spy.calls] == ["denied"]

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "session_key",
        [
            "cron:job-abc",
            "cron_legacy",
            "subagent:agent-1",
            "taskrunner:t1",
            "hook:h1",
            "secretary:s1",
            "_bg",
            "_hb",
            "",
        ],
    )
    async def test_set_project_rejected_for_headless_callers(
        self, session_key, tmp_path, monkeypatch, sel_spy
    ):
        """Callers without a user-facing surface (cron, sub-agent, task-runner,
        hook, background, empty key — and any FUTURE key shape, since the gate
        is a positive predicate that fails closed) must NOT retarget a slot's
        project: a cron turn can run on a user's dashboard slot
        (session="origin" injection) and a sub-agent shares its parent's slot,
        so allowing them would silently repoint the user's own session."""
        monkeypatch.setattr("kiro_crew.security.sensitive_path_refusal", lambda *a, **k: None)
        slot = _FakeSlot(project="/original")
        state = _FakeState()
        result = await apply_session_directive(
            state, slot, session_key, "set_project",
            {"project": str(tmp_path), "clear": False},
        )
        assert "Error" in result and "user-facing" in result
        assert slot.project == "/original"
        assert [c["outcome"] for c in sel_spy.calls] == ["denied"]

    @pytest.mark.asyncio
    async def test_returned_failure_is_audited_as_error_not_success(
        self, tmp_path, monkeypatch, sel_spy
    ):
        """Some appliers RETURN a readable failure instead of raising (invalid
        project dir). The audit must reflect that, not blanket 'success'."""
        monkeypatch.setattr("kiro_crew.security.sensitive_path_refusal", lambda *a, **k: None)
        slot = _FakeSlot(project="/original")
        state = _FakeState()
        missing = str(tmp_path / "definitely-not-a-directory")
        result = await apply_session_directive(
            state, slot, "dashboard:chat-1", "set_project",
            {"project": missing, "clear": False},
            producer_is_user_facing=True,
        )
        assert result.startswith("Error: not a directory")
        assert [c["outcome"] for c in sel_spy.calls] == ["error"]
        assert slot.project == "/original"

    @pytest.mark.asyncio
    async def test_refused_monitor_update_audits_denied(self, monkeypatch, sel_spy):
        """A monitor_update whose new cap is at/below the delivered cycle count
        is a REFUSED unattended-loop mutation — audited outcome='denied' (not
        'success'), returns its guidance message verbatim, and never raises."""

        class _Loop:
            id = "L1"
            cycle_count = 5
            max_cycles = 5
            active = True

        class _Svc:
            def get_by_slot(self, _b):
                return _Loop()

        monkeypatch.setattr("kiro_crew.autonudge.get_instance", lambda: _Svc())
        monkeypatch.setattr("kiro_crew.autonudge.binding_key_for", lambda sk: "bind-1")
        slot = _FakeSlot()
        state = _FakeState()
        result = await apply_session_directive(
            state, slot, "dashboard:chat-1", "monitor_update", {"patch": {"max_cycles": 3}}
        )
        assert "at or below" in result  # verbatim guidance, no "Error:" prefix
        assert [c["outcome"] for c in sel_spy.calls] == ["denied"]
        assert sel_spy.calls[0]["tool_name"] == "monitor_update"
