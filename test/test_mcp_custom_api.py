"""Tests for the manual MCP server management handlers.

Covers the wire contract of ``POST /api/mcp/custom`` (add custom servers)
and ``PUT /api/mcp/custom/{name}`` (replace a spec): the validation
matrix, all-or-nothing batch writes, collision refusal, the consent
default (disabled unless ``enable: true``), enabled-state preservation
on edit, and SEL audit logging.  No network, no real home directory.
"""

from __future__ import annotations

import json
import os
import stat
import threading
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from dashboard_owner_helpers import as_owner

_STDIO = {"command": "npx", "args": ["-y", "@acme/weather-mcp"], "env": {"KEY": ""}}
_REMOTE = {"url": "https://mcp.example.com/sse"}


def _rebuild_that_writes(**kwargs) -> Path:
    """A rebuild that wrote the spec: it reports the write the way the real one does."""
    wrote_out = kwargs.get("_wrote_out")
    if wrote_out is not None:
        wrote_out.append(True)
    return Path("/dev/null")


def _rebuild_that_declines(**_kwargs) -> Path:
    """A rebuild the shared-home guard refused: it returns the path and writes nothing."""
    return Path("/dev/null")


@pytest.fixture
def fake_home(tmp_path, monkeypatch):
    """Pin $HOME to tmp_path so all config paths resolve into a sandbox."""
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.delenv("KIROCREW_HOME", raising=False)
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    return tmp_path


@pytest.fixture
def sandbox(fake_home, monkeypatch):
    """Sandbox the mcp.py module-level config paths + collaborator seams."""
    from kiro_crew.dashboard.handlers import mcp as mcp_mod

    monkeypatch.setattr(mcp_mod, "_KIROCREW_MCP_JSON", fake_home / "kirocrew.mcp.json")
    monkeypatch.setattr(mcp_mod, "_GLOBAL_MCP_JSON", fake_home / "kiro.mcp.json")
    monkeypatch.setattr(mcp_mod, "_MCP_LOCK_PATH", fake_home / "kiro.mcp.lock")

    import kiro_crew.agent as agent_mod

    rebuild = MagicMock(side_effect=_rebuild_that_writes)
    monkeypatch.setattr(agent_mod, "rebuild_agent_config", rebuild)

    return SimpleNamespace(
        home=fake_home,
        kirocrew_json=fake_home / "kirocrew.mcp.json",
        rebuild=rebuild,
        mcp_mod=mcp_mod,
    )


@pytest.fixture
def fake_sel(monkeypatch):
    """Capture SEL calls made by the custom handlers."""
    from kiro_crew.dashboard.handlers import mcp_custom as mod

    instance = MagicMock()
    monkeypatch.setattr(mod, "sel", lambda: instance)
    return instance


def _make_app() -> web.Application:
    from kiro_crew.dashboard.handlers import mcp_custom as mod

    app = web.Application()
    state = MagicMock()
    # The add/update routes are owner-gated
    # (``handlers._shared.require_owner_dashboard_request``), and the predicate
    # reads ``state.owner_id`` — a bare MagicMock hands back a Mock, which no
    # caller can equal. ``""`` is the standalone-local shape ``as_owner``
    # installs, where the signed local bootstrap subject IS the owner.
    state.owner_id = ""
    app["state"] = state
    app.router.add_post("/api/mcp/custom", mod.api_mcp_custom_add)
    app.router.add_get("/api/mcp/custom/{name}", mod.api_mcp_custom_get)
    app.router.add_put("/api/mcp/custom/{name}", mod.api_mcp_custom_update)
    return as_owner(app)


async def _client() -> TestClient:
    client = TestClient(TestServer(_make_app()))
    await client.start_server()
    return client


def _written(sandbox) -> dict:
    """The mcpServers block currently on disk (empty when never written)."""
    if not sandbox.kirocrew_json.exists():
        return {}
    return json.loads(sandbox.kirocrew_json.read_text(encoding="utf-8")).get("mcpServers", {})


# POST /api/mcp/custom — add


@pytest.mark.asyncio
class TestCustomAdd:
    async def test_stdio_add_lands_disabled_by_default(self, sandbox, fake_sel):
        client = await _client()
        try:
            resp = await client.post("/api/mcp/custom", json={"servers": {"weather": _STDIO}})
            assert resp.status == 200
            body = await resp.json()
            assert body == {
                "ok": True,
                "added": ["weather"],
                "enabled": False,
                "agent_spec_rewritten": True,
            }
            entry = _written(sandbox)["weather"]
            assert entry["command"] == "npx"
            assert entry["args"] == ["-y", "@acme/weather-mcp"]
            assert entry["env"] == {"KEY": ""}
            # Consent default: never enabled without the explicit flag.
            assert entry["disabled"] is True
            assert sandbox.rebuild.called
        finally:
            await client.close()

    async def test_a_card_add_is_stamped_mount_only_and_a_page_add_is_not(self, sandbox, fake_sel):
        from kiro_crew.mcp_provenance import MOUNT_ONLY_KEY

        client = await _client()
        try:
            resp = await client.post(
                "/api/mcp/custom",
                json={"servers": {"weather": _STDIO}, "enable": True, "mount_only": True},
            )
            assert resp.status == 200
            resp = await client.post(
                "/api/mcp/custom", json={"servers": {"remote": _REMOTE}, "enable": True}
            )
            assert resp.status == 200
            written = _written(sandbox)
            assert written["weather"][MOUNT_ONLY_KEY] is True
            assert MOUNT_ONLY_KEY not in written["remote"]
            # An edit on the MCP page keeps the stamp: it is a carried field.
            resp = await client.put(
                "/api/mcp/custom/weather",
                json={"spec": {"command": "npx", "args": ["-y", "@acme/weather-mcp@2"]}},
            )
            assert resp.status == 200
            assert _written(sandbox)["weather"][MOUNT_ONLY_KEY] is True
        finally:
            await client.close()

    async def test_mount_only_must_be_a_boolean(self, sandbox, fake_sel):
        client = await _client()
        try:
            resp = await client.post(
                "/api/mcp/custom", json={"servers": {"weather": _STDIO}, "mount_only": "yes"}
            )
            assert resp.status == 400
            assert _written(sandbox) == {}
        finally:
            await client.close()

    async def test_enable_flag_is_honored(self, sandbox, fake_sel):
        client = await _client()
        try:
            resp = await client.post(
                "/api/mcp/custom", json={"servers": {"weather": _STDIO}, "enable": True}
            )
            assert resp.status == 200
            assert (await resp.json())["enabled"] is True
            assert "disabled" not in _written(sandbox)["weather"]
        finally:
            await client.close()

    async def test_remote_url_spec(self, sandbox, fake_sel):
        client = await _client()
        try:
            resp = await client.post("/api/mcp/custom", json={"servers": {"remote": _REMOTE}})
            assert resp.status == 200
            entry = _written(sandbox)["remote"]
            assert entry["url"] == _REMOTE["url"]
            assert entry["disabled"] is True
        finally:
            await client.close()

    async def test_remote_spec_keeps_scopes_and_client_id(self, sandbox, fake_sel):
        """A Connect writes the card's promised access; the entry must carry it."""
        spec = {
            "url": "https://api.githubcopilot.com/mcp/",
            "scopes": ["read:user", "read:org"],
            "clientId": "public-client-id",
        }
        client = await _client()
        try:
            resp = await client.post("/api/mcp/custom", json={"servers": {"github": spec}})
            assert resp.status == 200
            entry = _written(sandbox)["github"]
            assert entry["scopes"] == ["read:user", "read:org"]
            assert entry["clientId"] == "public-client-id"
        finally:
            await client.close()

    async def test_remote_spec_drops_empty_oauth_hints(self, sandbox, fake_sel):
        """Empty optionals are dropped, matching args/env — no noise keys on disk."""
        spec = {"url": "https://mcp.example.com/sse", "scopes": [], "clientId": ""}
        client = await _client()
        try:
            resp = await client.post("/api/mcp/custom", json={"servers": {"remote": spec}})
            assert resp.status == 400, "an empty clientId is malformed, not an omission"
            spec.pop("clientId")
            resp = await client.post("/api/mcp/custom", json={"servers": {"remote": spec}})
            assert resp.status == 200
            entry = _written(sandbox)["remote"]
            assert "scopes" not in entry
            assert "clientId" not in entry
        finally:
            await client.close()

    async def test_remote_spec_keeps_headers(self, sandbox, fake_sel):
        """The remote shape accepts headers so an authenticated server is
        authorable in one step, matching what the runtime and probe honor."""
        spec = {
            "url": "https://mcp.example.com/sse",
            "headers": {"Authorization": "Bearer fresh-secret", "X-Api-Key": "k"},
        }
        client = await _client()
        try:
            resp = await client.post("/api/mcp/custom", json={"servers": {"remote": spec}})
            assert resp.status == 200
            entry = _written(sandbox)["remote"]
            assert entry["headers"] == spec["headers"]
        finally:
            await client.close()

    @pytest.mark.skipif(os.name == "nt", reason="POSIX mode bits")
    async def test_store_is_owner_only_after_credential_write(self, sandbox, fake_sel):
        """A fresh store created by a headers add must not be world-readable —
        header values are credentials another local user could otherwise read."""
        spec = {"url": "https://mcp.example.com/sse", "headers": {"Authorization": "Bearer s"}}
        client = await _client()
        try:
            resp = await client.post("/api/mcp/custom", json={"servers": {"remote": spec}})
            assert resp.status == 200
            mode = stat.S_IMODE(sandbox.kirocrew_json.stat().st_mode)
            assert mode == 0o600, f"store mode {oct(mode)} leaks credentials"
        finally:
            await client.close()

    async def test_remote_spec_drops_empty_headers(self, sandbox, fake_sel):
        """An empty headers object is an omission, like empty args/env."""
        spec = {"url": "https://mcp.example.com/sse", "headers": {}}
        client = await _client()
        try:
            resp = await client.post("/api/mcp/custom", json={"servers": {"remote": spec}})
            assert resp.status == 200
            assert "headers" not in _written(sandbox)["remote"]
        finally:
            await client.close()

    async def test_multi_add_writes_all(self, sandbox, fake_sel):
        client = await _client()
        try:
            resp = await client.post(
                "/api/mcp/custom", json={"servers": {"a": _STDIO, "b": _REMOTE}}
            )
            assert resp.status == 200
            assert (await resp.json())["added"] == ["a", "b"]
            assert set(_written(sandbox)) == {"a", "b"}
        finally:
            await client.close()

    async def test_one_bad_entry_fails_whole_batch(self, sandbox, fake_sel):
        client = await _client()
        try:
            resp = await client.post(
                "/api/mcp/custom",
                json={"servers": {"good": _STDIO, "bad": {"command": ""}}},
            )
            assert resp.status == 400
            assert "bad" in (await resp.json())["error"]
            # Nothing written — all-or-nothing.
            assert _written(sandbox) == {}
        finally:
            await client.close()

    async def test_collision_409_lists_conflicts_and_writes_nothing(self, sandbox, fake_sel):
        sandbox.kirocrew_json.write_text(json.dumps({"mcpServers": {"weather": dict(_STDIO)}}))
        client = await _client()
        try:
            resp = await client.post(
                "/api/mcp/custom", json={"servers": {"weather": _REMOTE, "fresh": _REMOTE}}
            )
            assert resp.status == 409
            body = await resp.json()
            assert body["conflicts"] == ["weather"]
            assert "fresh" not in _written(sandbox)
            outcome = fake_sel.log_api_access.call_args.kwargs["outcome"]
            assert outcome == "denied"
        finally:
            await client.close()

    async def test_sel_logged_on_success(self, sandbox, fake_sel):
        client = await _client()
        try:
            await client.post("/api/mcp/custom", json={"servers": {"weather": _STDIO}})
            kwargs = fake_sel.log_api_access.call_args.kwargs
            assert kwargs["operation"] == "mcp_custom_add"
            assert kwargs["outcome"] == "ok"
            assert "weather" in kwargs["resources"]
        finally:
            await client.close()

    @pytest.mark.parametrize(
        "spec,fragment",
        [
            ({"command": "npx", "url": "https://x.example"}, "both"),
            ({}, "needs"),
            ({"command": "npx", "cwd": "/tmp"}, "unknown spec key 'cwd'"),
            ({"command": 42}, "non-empty string"),
            ({"command": "npx", "args": ["ok", 7]}, "list of strings"),
            ({"command": "npx", "env": {"K": 1}}, "string values"),
            ({"url": "ftp://mcp.example.com"}, "http(s)"),
            ({"url": "https://x.example", "env": {"K": "v"}}, "not valid on a remote"),
            ({"url": "https://x.example", "scopes": "read"}, "list of non-empty strings"),
            ({"url": "https://x.example", "scopes": ["read", 7]}, "list of non-empty strings"),
            ({"url": "https://x.example", "scopes": ["read", ""]}, "list of non-empty strings"),
            ({"url": "https://x.example", "clientId": ""}, "'clientId' must be a non-empty"),
            ({"url": "https://x.example", "clientId": "   "}, "'clientId' must be a non-empty"),
            ({"url": "https://x.example", "clientId": 42}, "'clientId' must be a non-empty"),
            ({"command": "npx", "scopes": ["read"]}, "not valid on a stdio"),
            ({"command": "npx", "clientId": "public-id"}, "not valid on a stdio"),
            ({"command": "npx", "headers": {"A": "b"}}, "not valid on a stdio"),
            ({"url": "https://x.example", "headers": "Bearer x"}, "object of string values"),
            ({"url": "https://x.example", "headers": {"A": 7}}, "object of string values"),
            ({"url": "https://x.example", "headers": {"": "v"}}, "object of string values"),
            ({"url": "https://x.example", "headers": {" ": "v"}}, "object of string values"),
            (
                {"url": "https://x.example", "headers": {"A": "[REDACTED: credential]"}},
                "redacted",
            ),
            (
                {"url": "https://x.example", "headers": {"A": "v\r\nX-Evil: y"}},
                "control characters",
            ),
            (
                {"url": "https://x.example", "headers": {"A\n": "v"}},
                "control characters",
            ),
            ("npx -y thing", "must be an object"),
        ],
    )
    async def test_invalid_spec_matrix_400(self, sandbox, fake_sel, spec, fragment):
        client = await _client()
        try:
            resp = await client.post("/api/mcp/custom", json={"servers": {"s": spec}})
            assert resp.status == 400
            assert fragment in (await resp.json())["error"]
            assert _written(sandbox) == {}
        finally:
            await client.close()

    @pytest.mark.parametrize(
        "body,fragment",
        [
            ({"servers": {}}, "non-empty"),
            ({"servers": []}, "non-empty"),
            ({}, "non-empty"),
            ({"servers": {"ok name": _STDIO}}, "invalid server name"),
            ({"servers": {"../evil": _STDIO}}, "invalid server name"),
            ({"servers": {"s": _STDIO}, "enable": "yes"}, "boolean"),
        ],
    )
    async def test_invalid_body_matrix_400(self, sandbox, fake_sel, body, fragment):
        client = await _client()
        try:
            resp = await client.post("/api/mcp/custom", json=body)
            assert resp.status == 400
            assert fragment in (await resp.json())["error"]
        finally:
            await client.close()

    async def test_non_json_body_400(self, sandbox, fake_sel):
        client = await _client()
        try:
            resp = await client.post("/api/mcp/custom", data=b"not json")
            assert resp.status == 400
        finally:
            await client.close()

    async def test_too_many_servers_400(self, sandbox, fake_sel):
        client = await _client()
        try:
            servers = {f"s{i}": dict(_REMOTE) for i in range(21)}
            resp = await client.post("/api/mcp/custom", json={"servers": servers})
            assert resp.status == 400
            assert "too many" in (await resp.json())["error"]
        finally:
            await client.close()


# PUT /api/mcp/custom/{name} — edit


@pytest.mark.asyncio
class TestCustomUpdate:
    async def test_replaces_spec_and_preserves_disabled_state(self, sandbox, fake_sel):
        entry = dict(_STDIO, disabled=True)
        sandbox.kirocrew_json.write_text(json.dumps({"mcpServers": {"weather": entry}}))
        client = await _client()
        try:
            resp = await client.put("/api/mcp/custom/weather", json={"spec": _REMOTE})
            assert resp.status == 200
            assert await resp.json() == {
                "ok": True,
                "name": "weather",
                "agent_spec_rewritten": True,
            }
            written = _written(sandbox)["weather"]
            assert written["url"] == _REMOTE["url"]
            assert "command" not in written  # old stdio keys fully replaced
            assert written["disabled"] is True  # edit is not consent to run
            assert sandbox.rebuild.called
        finally:
            await client.close()

    @pytest.mark.parametrize(("disabled", "applied"), [(False, 1), (True, 0)])
    async def test_the_broker_has_the_edit_before_the_answer(
        self, sandbox, fake_sel, disabled, applied
    ):
        entry = dict(_STDIO, disabled=True) if disabled else dict(_STDIO)
        sandbox.kirocrew_json.write_text(json.dumps({"mcpServers": {"weather": entry}}))
        new_spec = dict(_STDIO, args=["-y", "@acme/weather-mcp@2"])
        seen: list = []

        async def apply() -> bool:
            seen.append(_written(sandbox)["weather"]["args"])
            return True

        app = _make_app()
        app["state"]._mcp_declarations_apply = apply
        client = TestClient(TestServer(app))
        await client.start_server()
        try:
            resp = await client.put("/api/mcp/custom/weather", json={"spec": new_spec})
            assert resp.status == 200
            assert seen == [new_spec["args"]] * applied
        finally:
            await client.close()

    async def test_enabled_server_stays_enabled(self, sandbox, fake_sel):
        sandbox.kirocrew_json.write_text(json.dumps({"mcpServers": {"weather": dict(_STDIO)}}))
        client = await _client()
        try:
            new_spec = dict(_STDIO, args=["-y", "@acme/weather-mcp@2"])
            resp = await client.put("/api/mcp/custom/weather", json={"spec": new_spec})
            assert resp.status == 200
            written = _written(sandbox)["weather"]
            assert written["args"] == ["-y", "@acme/weather-mcp@2"]
            assert "disabled" not in written
        finally:
            await client.close()

    async def test_spec_cannot_smuggle_disabled_false(self, sandbox, fake_sel):
        """A pasted spec carrying ``disabled: false`` must not enable the server."""
        entry = dict(_STDIO, disabled=True)
        sandbox.kirocrew_json.write_text(json.dumps({"mcpServers": {"weather": entry}}))
        client = await _client()
        try:
            resp = await client.put(
                "/api/mcp/custom/weather", json={"spec": dict(_REMOTE, disabled=False)}
            )
            assert resp.status == 200
            assert _written(sandbox)["weather"]["disabled"] is True
        finally:
            await client.close()

    async def test_unknown_server_404(self, sandbox, fake_sel):
        client = await _client()
        try:
            resp = await client.put("/api/mcp/custom/ghost", json={"spec": _REMOTE})
            assert resp.status == 404
            assert _written(sandbox) == {}
        finally:
            await client.close()

    async def test_invalid_name_400(self, sandbox, fake_sel):
        client = await _client()
        try:
            resp = await client.put("/api/mcp/custom/..evil", json={"spec": _REMOTE})
            assert resp.status == 400
        finally:
            await client.close()

    async def test_invalid_spec_400_and_nothing_written(self, sandbox, fake_sel):
        sandbox.kirocrew_json.write_text(json.dumps({"mcpServers": {"weather": dict(_STDIO)}}))
        client = await _client()
        try:
            resp = await client.put("/api/mcp/custom/weather", json={"spec": {"command": ""}})
            assert resp.status == 400
            assert _written(sandbox)["weather"]["command"] == "npx"
        finally:
            await client.close()

    async def test_sel_logged_on_update(self, sandbox, fake_sel):
        sandbox.kirocrew_json.write_text(json.dumps({"mcpServers": {"weather": dict(_STDIO)}}))
        client = await _client()
        try:
            await client.put("/api/mcp/custom/weather", json={"spec": _REMOTE})
            kwargs = fake_sel.log_api_access.call_args.kwargs
            assert kwargs["operation"] == "mcp_custom_update"
            assert kwargs["outcome"] == "ok"
        finally:
            await client.close()

    async def test_put_can_author_headers_when_none_stored(self, sandbox, fake_sel):
        """An entry without stored headers accepts them like a fresh add —
        there is no prior credential a redacted round-trip could clobber."""
        entry = {"url": "https://mcp.example.com/sse", "disabled": True}
        sandbox.kirocrew_json.write_text(json.dumps({"mcpServers": {"remote": entry}}))
        client = await _client()
        try:
            spec = {"url": entry["url"], "headers": {"Authorization": "Bearer fresh"}}
            resp = await client.put("/api/mcp/custom/remote", json={"spec": spec})
            assert resp.status == 200
            written = _written(sandbox)["remote"]
            assert written["headers"] == {"Authorization": "Bearer fresh"}
            assert written["disabled"] is True, "editing is not consent to run"
        finally:
            await client.close()

    async def test_put_can_author_headers_over_an_empty_stored_map(self, sandbox, fake_sel):
        """An empty stored headers map carries no credential — presence alone
        must not make the entry permanently header-unauthorable."""
        entry = {"url": "https://mcp.example.com/sse", "headers": {}}
        sandbox.kirocrew_json.write_text(json.dumps({"mcpServers": {"remote": entry}}))
        client = await _client()
        try:
            spec = {"url": entry["url"], "headers": {"Authorization": "Bearer fresh"}}
            resp = await client.put("/api/mcp/custom/remote", json={"spec": spec})
            assert resp.status == 200
            assert _written(sandbox)["remote"]["headers"] == {"Authorization": "Bearer fresh"}
        finally:
            await client.close()

    async def test_put_placeholder_keeps_value_and_new_value_replaces(self, sandbox, fake_sel):
        """A header left as the exact placeholder keeps its stored value; a
        header given a new value is replaced, in the same save."""
        raw_headers = {"Authorization": "Bearer old-secret", "X-Api-Key": "kept-key"}
        entry = {
            "url": "https://mcp.example.com/sse",
            "headers": raw_headers,
            "disabledTools": ["write_file"],
        }
        sandbox.kirocrew_json.write_text(json.dumps({"mcpServers": {"remote": entry}}))
        client = await _client()
        try:
            resp = await client.get("/api/mcp/custom/remote")
            spec = (await resp.json())["spec"]
            spec["headers"]["Authorization"] = "Bearer new-secret"
            resp = await client.put("/api/mcp/custom/remote", json={"spec": spec})
            assert resp.status == 200
            body = await resp.text()
            assert "kept-key" not in body and "new-secret" not in body
            written = _written(sandbox)["remote"]
            assert written["headers"] == {
                "Authorization": "Bearer new-secret",
                "X-Api-Key": "kept-key",
            }
            assert written["disabledTools"] == ["write_file"]
        finally:
            await client.close()

    @pytest.mark.parametrize(
        ("mutate", "reason"),
        [
            pytest.param(
                lambda h: h.__setitem__("Authorization", ""),
                "'Authorization' can't be empty",
                id="empty-value",
            ),
            pytest.param(
                lambda h: h.__setitem__("Authorization", "   "),
                "'Authorization' can't be empty",
                id="spaces-only-value",
            ),
            pytest.param(
                lambda h: h.__setitem__("Authorization", h["Authorization"] + "x"),
                "'Authorization' mixes",
                id="altered-placeholder",
            ),
            pytest.param(
                lambda h: h.__setitem__("Authorization", "Bearer " + h["Authorization"]),
                "'Authorization' mixes",
                id="placeholder-inside-value",
            ),
            pytest.param(
                lambda h: h.__setitem__("X-Other", h.pop("Authorization")),
                "'X-Other' has no saved value to keep",
                id="placeholder-under-another-name",
            ),
            pytest.param(
                lambda h: h.__setitem__("X-New", ""),
                "'X-New' can't be empty",
                id="added-without-a-value",
            ),
        ],
    )
    async def test_put_refuses_other_stored_header_edits(self, sandbox, fake_sel, mutate, reason):
        """Only the exact placeholder under its own name keeps a value and only
        a new value replaces one; anything else is refused and nothing written."""
        raw_headers = {"Authorization": "Bearer old-secret", "X-Api-Key": "kept-key"}
        entry = {"url": "https://mcp.example.com/sse", "headers": raw_headers}
        sandbox.kirocrew_json.write_text(json.dumps({"mcpServers": {"remote": entry}}))
        client = await _client()
        try:
            resp = await client.get("/api/mcp/custom/remote")
            spec = (await resp.json())["spec"]
            mutate(spec["headers"])
            resp = await client.put("/api/mcp/custom/remote", json={"spec": spec})
            assert resp.status == 400
            payload = await resp.json()
            assert payload["code"] == "stored_headers_not_editable"
            assert reason in payload["error"]
            assert "old-secret" not in json.dumps(payload)
            assert _written(sandbox)["remote"]["headers"] == raw_headers
        finally:
            await client.close()

    @pytest.mark.parametrize(
        ("submitted", "expected"),
        [
            pytest.param(
                {"Authorization": "KEEP", "X-New": "fresh"},
                {"Authorization": "Bearer old-secret", "X-New": "fresh"},
                id="one-removed-one-added",
            ),
            pytest.param({"X-Token": "typed"}, {"X-Token": "typed"}, id="renamed-with-a-value"),
            pytest.param({}, None, id="all-removed"),
        ],
    )
    async def test_put_adds_removes_and_renames_headers(
        self, sandbox, fake_sel, submitted, expected
    ):
        """Names change in place, so an edit never costs the tool restrictions
        and the enabled state that removing and re-adding the server would."""
        from kiro_crew.mcp_discovery import MCP_REDACTED_HEADER_VALUE

        entry = {
            "url": "https://mcp.example.com/sse",
            "headers": {"Authorization": "Bearer old-secret", "X-Api-Key": "kept-key"},
            "disabledTools": ["write_file"],
        }
        sandbox.kirocrew_json.write_text(json.dumps({"mcpServers": {"remote": entry}}))
        headers = {k: MCP_REDACTED_HEADER_VALUE if v == "KEEP" else v for k, v in submitted.items()}
        client = await _client()
        try:
            spec = {"url": entry["url"], "headers": headers}
            resp = await client.put("/api/mcp/custom/remote", json={"spec": spec})
            assert resp.status == 200, await resp.text()
            written = _written(sandbox)["remote"]
            assert written.get("headers") == expected
            assert written["disabledTools"] == ["write_file"]
            assert not written.get("disabled")
        finally:
            await client.close()

    async def test_empty_value_refusal_quotes_the_placeholder_exactly(self, sandbox, fake_sel):
        """The refusal shows the exact text to put back, quoted, so it reads as
        something to type and not as a label."""
        from kiro_crew.mcp_discovery import MCP_REDACTED_HEADER_VALUE

        entry = {"url": "https://mcp.example.com/sse", "headers": {"Authorization": "Bearer s"}}
        sandbox.kirocrew_json.write_text(json.dumps({"mcpServers": {"remote": entry}}))
        client = await _client()
        try:
            resp = await client.get("/api/mcp/custom/remote")
            spec = (await resp.json())["spec"]
            spec["headers"]["Authorization"] = ""
            resp = await client.put("/api/mcp/custom/remote", json={"spec": spec})
            assert resp.status == 400
            error = (await resp.json())["error"]
            assert f'"{MCP_REDACTED_HEADER_VALUE}" exactly' in error
        finally:
            await client.close()

    async def test_put_rejects_redaction_marker_as_fresh_header_value(self, sandbox, fake_sel):
        """A spec pasted from another server's read payload carries the marker;
        writing it would store a nonsense credential that fails auth silently."""
        from kiro_crew.mcp_discovery import MCP_REDACTED_HEADER_VALUE

        entry = {"url": "https://mcp.example.com/sse"}
        sandbox.kirocrew_json.write_text(json.dumps({"mcpServers": {"remote": entry}}))
        client = await _client()
        try:
            spec = {"url": entry["url"], "headers": {"Authorization": MCP_REDACTED_HEADER_VALUE}}
            resp = await client.put("/api/mcp/custom/remote", json={"spec": spec})
            assert resp.status == 400
            assert "redacted" in (await resp.json())["error"]
            assert "headers" not in _written(sandbox)["remote"]
        finally:
            await client.close()


# GET /api/mcp/custom/{name} — raw spec for the edit modal


@pytest.mark.asyncio
class TestCustomGet:
    async def test_returns_full_spec_with_env_names(self, sandbox, fake_sel):
        from kiro_crew.mcp_discovery import MCP_REDACTED_HEADER_VALUE

        entry = dict(_STDIO, disabled=True)
        sandbox.kirocrew_json.write_text(json.dumps({"mcpServers": {"weather": entry}}))
        client = await _client()
        try:
            resp = await client.get("/api/mcp/custom/weather")
            assert resp.status == 200
            body = await resp.json()
            assert body["name"] == "weather"
            assert body["enabled"] is False
            # env names stay for prefill; their values are preserve-only markers.
            assert body["spec"]["env"] == {"KEY": MCP_REDACTED_HEADER_VALUE}
            assert "disabled" not in body["spec"]
        finally:
            await client.close()

    async def test_env_values_are_redacted_on_read(self, sandbox, fake_sel):
        """A read shows env names only: their values are often credentials."""
        raw_env = {"API_TOKEN": "sk-live-env-secret", "REGION": "us-west-2"}
        entry = {"command": "npx", "args": ["-y", "@acme/weather-mcp"], "env": raw_env}
        sandbox.kirocrew_json.write_text(json.dumps({"mcpServers": {"weather": entry}}))
        client = await _client()
        try:
            resp = await client.get("/api/mcp/custom/weather")
            assert resp.status == 200
            text = await resp.text()
            assert "sk-live-env-secret" not in text
            assert "us-west-2" not in text
            spec = json.loads(text)["spec"]
            assert set(spec["env"]) == set(raw_env)
            assert set(spec["env"].values()) == {"[REDACTED: credential]"}
            assert spec["command"] == "npx" and spec["args"] == entry["args"]
        finally:
            await client.close()

    async def test_redacted_env_round_trip_keeps_real_values(self, sandbox, fake_sel):
        """Saving the read payload with another field edited keeps every env value."""
        raw_env = {"API_TOKEN": "sk-live-env-secret", "REGION": "us-west-2"}
        entry = {"command": "npx", "args": ["-y", "@acme/weather-mcp"], "env": raw_env}
        sandbox.kirocrew_json.write_text(json.dumps({"mcpServers": {"weather": entry}}))
        client = await _client()
        try:
            spec = (await (await client.get("/api/mcp/custom/weather")).json())["spec"]
            spec["args"] = ["-y", "@acme/weather-mcp@2"]
            resp = await client.put("/api/mcp/custom/weather", json={"spec": spec})
            assert resp.status == 200
            assert "sk-live-env-secret" not in await resp.text()
            written = _written(sandbox)["weather"]
            assert written["env"] == raw_env
            assert written["args"] == ["-y", "@acme/weather-mcp@2"]
        finally:
            await client.close()

    async def test_env_edit_keeps_placeholders_replaces_adds_and_removes(self, sandbox, fake_sel):
        """Env stays editable: a placeholder keeps its value, a typed value
        replaces it, a new name is added and a dropped name is removed."""
        raw_env = {"API_TOKEN": "old-secret", "KEEP": "kept-secret", "GONE": "gone-secret"}
        entry = {"command": "npx", "env": raw_env}
        sandbox.kirocrew_json.write_text(json.dumps({"mcpServers": {"weather": entry}}))
        client = await _client()
        try:
            spec = (await (await client.get("/api/mcp/custom/weather")).json())["spec"]
            spec["env"]["API_TOKEN"] = "new-secret"
            spec["env"]["ADDED"] = "added-value"
            del spec["env"]["GONE"]
            resp = await client.put("/api/mcp/custom/weather", json={"spec": spec})
            assert resp.status == 200
            assert _written(sandbox)["weather"]["env"] == {
                "API_TOKEN": "new-secret",
                "KEEP": "kept-secret",
                "ADDED": "added-value",
            }
        finally:
            await client.close()

    @pytest.mark.parametrize(
        ("mutate", "reason"),
        [
            pytest.param(
                lambda e: e.__setitem__("OTHER", e.pop("API_TOKEN")),
                "'OTHER' has no saved value",
                id="placeholder-under-another-name",
            ),
            pytest.param(
                lambda e: e.__setitem__("API_TOKEN", "x" + e["API_TOKEN"]),
                "'API_TOKEN' mixes",
                id="placeholder-inside-value",
            ),
        ],
    )
    async def test_env_placeholder_misuse_is_refused(self, sandbox, fake_sel, mutate, reason):
        """A placeholder that cannot name one saved value is refused, nothing written."""
        raw_env = {"API_TOKEN": "old-secret"}
        entry = {"command": "npx", "env": raw_env}
        sandbox.kirocrew_json.write_text(json.dumps({"mcpServers": {"weather": entry}}))
        client = await _client()
        try:
            spec = (await (await client.get("/api/mcp/custom/weather")).json())["spec"]
            mutate(spec["env"])
            resp = await client.put("/api/mcp/custom/weather", json={"spec": spec})
            assert resp.status == 400
            payload = await resp.json()
            assert payload["code"] == "env_placeholder_refused"
            assert reason in payload["error"]
            assert "old-secret" not in json.dumps(payload)
            assert _written(sandbox)["weather"]["env"] == raw_env
        finally:
            await client.close()

    @pytest.mark.parametrize("stored_env", [None, {}], ids=["no-env", "empty-env"])
    async def test_put_rejects_redaction_marker_as_fresh_env_value(
        self, sandbox, fake_sel, stored_env
    ):
        """With no saved env to keep, the marker is a pasted read payload, not a value."""
        from kiro_crew.mcp_discovery import MCP_REDACTED_HEADER_VALUE

        entry: dict = {"command": "npx"}
        if stored_env is not None:
            entry["env"] = stored_env
        sandbox.kirocrew_json.write_text(json.dumps({"mcpServers": {"weather": entry}}))
        client = await _client()
        try:
            spec = {"command": "npx", "env": {"API_TOKEN": MCP_REDACTED_HEADER_VALUE}}
            resp = await client.put("/api/mcp/custom/weather", json={"spec": spec})
            assert resp.status == 400
            assert "redacted" in (await resp.json())["error"]
            assert not _written(sandbox)["weather"].get("env")
        finally:
            await client.close()

    async def test_add_rejects_redaction_marker_as_env_value(self, sandbox, fake_sel):
        from kiro_crew.mcp_discovery import MCP_REDACTED_HEADER_VALUE

        client = await _client()
        try:
            spec = {"command": "npx", "env": {"API_TOKEN": MCP_REDACTED_HEADER_VALUE}}
            resp = await client.post("/api/mcp/custom", json={"servers": {"weather": spec}})
            assert resp.status == 400
            assert "redacted" in (await resp.json())["error"]
            assert _written(sandbox) == {}
        finally:
            await client.close()

    async def test_oauth_hints_round_trip_without_echoing_authorization(self, sandbox, fake_sel):
        """scopes/clientId survive GET→PUT unchanged, alongside a header entry."""
        entry = {
            "url": "https://api.githubcopilot.com/mcp/",
            "headers": {"Authorization": "Bearer custom-secret"},
            "scopes": ["read:user"],
            "clientId": "public-client-id",
        }
        sandbox.kirocrew_json.write_text(json.dumps({"mcpServers": {"github": entry}}))
        client = await _client()
        try:
            resp = await client.get("/api/mcp/custom/github")
            assert resp.status == 200
            body = await resp.json()
            assert body["spec"]["scopes"] == ["read:user"]
            assert body["spec"]["clientId"] == "public-client-id"

            resp = await client.put("/api/mcp/custom/github", json={"spec": body["spec"]})
            assert resp.status == 200
            written = _written(sandbox)["github"]
            assert written["scopes"] == ["read:user"]
            assert written["clientId"] == "public-client-id"
            assert written["headers"] == {"Authorization": "Bearer custom-secret"}
        finally:
            await client.close()

    async def test_redacted_headers_round_trip_without_overwriting_values(self, sandbox, fake_sel):
        raw_headers = {
            "Authorization": "Bearer custom-secret",
            "X-Api-Key": "custom-api-key",
        }
        entry = {"url": "https://mcp.example.com/sse", "headers": raw_headers}
        sandbox.kirocrew_json.write_text(json.dumps({"mcpServers": {"remote": entry}}))
        client = await _client()
        try:
            resp = await client.get("/api/mcp/custom/remote")
            assert resp.status == 200
            body = await resp.json()
            assert set(body["spec"]["headers"]) == set(raw_headers)
            assert set(body["spec"]["headers"].values()) == {"[REDACTED: credential]"}
            assert "custom-secret" not in json.dumps(body)
            assert "custom-api-key" not in json.dumps(body)

            resp = await client.put("/api/mcp/custom/remote", json={"spec": body["spec"]})
            assert resp.status == 200
            assert _written(sandbox)["remote"]["headers"] == raw_headers
        finally:
            await client.close()

    @pytest.mark.parametrize("headers", ["as-read", "left-out", "one-kept"])
    async def test_url_change_never_takes_a_stored_header_along(self, sandbox, fake_sel, headers):
        """A credential is scoped to the address it was typed for: keeping it
        across a url change would send it to a different origin."""
        raw_headers = {"Authorization": "Bearer custom-secret", "X-Api-Key": "k"}
        entry = {"url": "https://old.example.com/sse", "headers": raw_headers}
        sandbox.kirocrew_json.write_text(json.dumps({"mcpServers": {"remote": entry}}))
        client = await _client()
        try:
            resp = await client.get("/api/mcp/custom/remote")
            assert resp.status == 200
            spec = (await resp.json())["spec"]

            spec["url"] = "https://new.example.net/sse"
            if headers == "left-out":
                del spec["headers"]
            elif headers == "one-kept":
                spec["headers"]["Authorization"] = "Bearer typed-again"
            resp = await client.put("/api/mcp/custom/remote", json={"spec": spec})
            assert resp.status == 400
            payload = await resp.json()
            assert payload["code"] == "url_change_with_stored_headers"
            # Nothing was written: the secret still sits beside its own host.
            written = _written(sandbox)["remote"]
            assert written["url"] == "https://old.example.com/sse"
            assert written["headers"] == raw_headers
        finally:
            await client.close()

    @pytest.mark.parametrize(
        "headers", [{"Authorization": "Bearer typed-again"}, {}], ids=["typed-again", "removed"]
    )
    async def test_url_changes_when_no_stored_header_is_kept(self, sandbox, fake_sel, headers):
        entry = {
            "url": "https://old.example.com/sse",
            "headers": {"Authorization": "Bearer custom-secret"},
        }
        sandbox.kirocrew_json.write_text(json.dumps({"mcpServers": {"remote": entry}}))
        client = await _client()
        try:
            spec = {"url": "https://new.example.net/sse", "headers": headers}
            resp = await client.put("/api/mcp/custom/remote", json={"spec": spec})
            assert resp.status == 200, await resp.text()
            written = _written(sandbox)["remote"]
            assert written["url"] == "https://new.example.net/sse"
            assert written.get("headers", {}) == headers
            assert "custom-secret" not in sandbox.kirocrew_json.read_text()
        finally:
            await client.close()

    async def test_unknown_404_and_bad_name_400(self, sandbox, fake_sel):
        client = await _client()
        try:
            assert (await client.get("/api/mcp/custom/ghost")).status == 404
            assert (await client.get("/api/mcp/custom/..evil")).status == 400
        finally:
            await client.close()


@pytest.mark.asyncio
class TestMalformedConfigNeverClobbered:
    """A malformed existing mcp.json must fail the add — never be coerced
    to {} and atomically replaced, destroying every configured server
    while reporting success (GPT 5.6 HIGH on the lenient loader)."""

    async def test_add_refuses_to_write_over_malformed_file(self, sandbox, fake_sel):
        sandbox.kirocrew_json.write_text("{not json")
        client = await _client()
        try:
            resp = await client.post("/api/mcp/custom", json={"servers": {"weather": dict(_STDIO)}})
            assert resp.status == 500
            assert "malformed" in (await resp.json())["error"]
            # The broken file is untouched — nothing was clobbered.
            assert sandbox.kirocrew_json.read_text(encoding="utf-8") == "{not json"
        finally:
            await client.close()

    async def test_add_on_a_commented_store_is_the_coded_409_not_malformed(self, sandbox, fake_sel):
        """A JSONC store is valid: the add answers the same coded 409 the other
        writers do, never the 500 that tells the user to remove the file."""
        text = '{\n  // my servers\n  "mcpServers": {"keep": {"command": "node"}}\n}\n'
        sandbox.kirocrew_json.write_text(text, encoding="utf-8")
        client = await _client()
        try:
            resp = await client.post("/api/mcp/custom", json={"servers": {"weather": dict(_STDIO)}})
            body = await resp.json()
            assert (resp.status, body.get("code")) == (409, "mcp_config_has_comments"), body
            assert sandbox.kirocrew_json.read_text(encoding="utf-8") == text
        finally:
            await client.close()

    async def test_add_on_an_unreadable_store_is_coded_unreadable_not_malformed(
        self, sandbox, fake_sel, monkeypatch
    ):
        """A store another program holds may be valid: the add is refused as
        unreadable, never as malformed with advice to remove the file."""
        text = json.dumps({"mcpServers": {"keep": {"command": "node"}}})
        sandbox.kirocrew_json.write_text(text, encoding="utf-8")
        real_read_text = Path.read_text

        def held_read_text(self, *args, **kwargs):
            if self == sandbox.kirocrew_json:
                raise PermissionError(13, "held by another program", str(self))
            return real_read_text(self, *args, **kwargs)

        monkeypatch.setattr(Path, "read_text", held_read_text)
        client = await _client()
        try:
            resp = await client.post("/api/mcp/custom", json={"servers": {"weather": dict(_STDIO)}})
            body = await resp.json()
            assert (resp.status, body) == (
                500,
                {"error": "cannot read the Kiro Crew mcp.json", "code": "config_unreadable"},
            )
            assert sandbox.kirocrew_json.read_bytes() == text.encode("utf-8")
            resources = fake_sel.log_api_access.call_args.kwargs["resources"]
            assert resources == "mcp.json unreadable — write refused"
        finally:
            await client.close()

    @pytest.mark.parametrize("edit", [False, True], ids=["add", "edit"])
    async def test_a_store_that_cannot_be_written_is_named_with_the_cause(
        self, sandbox, fake_sel, monkeypatch, edit
    ):
        text = json.dumps({"mcpServers": {"weather": dict(_STDIO)}} if edit else {})
        sandbox.kirocrew_json.write_text(text, encoding="utf-8")

        def read_only(path, *args, **kwargs):
            raise OSError(30, "Read-only file system", f"{path}.tmp")

        monkeypatch.setattr(sandbox.mcp_mod, "atomic_write", read_only)
        client = await _client()
        try:
            if edit:
                resp = await client.put("/api/mcp/custom/weather", json={"spec": dict(_REMOTE)})
            else:
                resp = await client.post(
                    "/api/mcp/custom", json={"servers": {"weather": dict(_STDIO)}}
                )
            assert (resp.status, await resp.json()) == (
                500,
                {
                    "error": "could not write ~/kirocrew.mcp.json (Read-only file system)",
                    "code": "config_write_failed",
                },
            )
            assert sandbox.kirocrew_json.read_text(encoding="utf-8") == text
        finally:
            await client.close()

    async def test_add_refuses_non_object_mcpservers(self, sandbox, fake_sel):
        sandbox.kirocrew_json.write_text(json.dumps({"mcpServers": ["broken"]}))
        client = await _client()
        try:
            resp = await client.post("/api/mcp/custom", json={"servers": {"weather": dict(_STDIO)}})
            assert resp.status == 500
            assert json.loads(sandbox.kirocrew_json.read_text(encoding="utf-8"))["mcpServers"] == [
                "broken"
            ]
        finally:
            await client.close()

    async def test_add_preserves_existing_entries(self, sandbox, fake_sel):
        sandbox.kirocrew_json.write_text(
            json.dumps({"mcpServers": {"existing": {"command": "keepme"}}})
        )
        client = await _client()
        try:
            resp = await client.post("/api/mcp/custom", json={"servers": {"weather": dict(_STDIO)}})
            assert resp.status == 200
            servers = json.loads(sandbox.kirocrew_json.read_text(encoding="utf-8"))["mcpServers"]
            assert servers["existing"] == {"command": "keepme"}
            assert servers["weather"]["disabled"] is True
        finally:
            await client.close()


@pytest.mark.asyncio
class TestCarriedKeyRoundTrip:
    """GET→PUT round-trip of entries carrying non-allowlisted keys.

    Entries legitimately carry keys other flows write (``disabledTools``,
    ``autoApprove``, ``headers``).  A save of the unmodified GET payload
    must succeed and those keys must survive verbatim — dropping
    ``disabledTools`` on save would silently widen the agent's tool
    surface (Arbiter blocking item on the v1 strict allowlist)."""

    _ENTRY = {
        "command": "npx",
        "args": ["-y", "@acme/weather-mcp"],
        "disabledTools": ["dangerous_tool"],
        "disabled": True,
    }

    def _seed(self, sandbox) -> None:
        sandbox.kirocrew_json.write_text(json.dumps({"mcpServers": {"weather": self._ENTRY}}))

    async def test_unmodified_get_payload_saves_and_preserves_keys(self, sandbox, fake_sel):
        self._seed(sandbox)
        client = await _client()
        try:
            got = await (await client.get("/api/mcp/custom/weather")).json()
            resp = await client.put("/api/mcp/custom/weather", json={"spec": got["spec"]})
            assert resp.status == 200
            data = json.loads(sandbox.kirocrew_json.read_text(encoding="utf-8"))
            entry = data["mcpServers"]["weather"]
            assert entry["disabledTools"] == ["dangerous_tool"]
            assert entry["disabled"] is True  # enabled state also preserved
        finally:
            await client.close()

    async def test_the_authorship_marker_is_the_one_carried_key_not_preserved(
        self, sandbox, fake_sel
    ):
        """A hand-added marker in the store cannot ride a save back out.

        Other non-allowlisted keys round-trip. The marker means Kiro Crew wrote into a
        file it does NOT own, so keeping it would let a hand-edit claim management.
        """
        from kiro_crew.mcp_provenance import MARKER_KEY

        sandbox.kirocrew_json.write_text(
            json.dumps(
                {
                    "mcpServers": {
                        "weather": {**self._ENTRY, MARKER_KEY: {"managed": True}},
                    }
                }
            )
        )
        client = await _client()
        try:
            got = await (await client.get("/api/mcp/custom/weather")).json()
            resp = await client.put("/api/mcp/custom/weather", json={"spec": got["spec"]})
            assert resp.status == 200
            entry = json.loads(sandbox.kirocrew_json.read_text(encoding="utf-8"))["mcpServers"][
                "weather"
            ]
            assert MARKER_KEY not in entry
            assert entry["disabledTools"] == ["dangerous_tool"], "real carried keys still survive"

            # A FRESH add tolerates no such key, so a pasted block cannot claim
            # management for a server the dashboard has never written.
            resp = await client.post(
                "/api/mcp/custom",
                json={"servers": {"pasted": {"command": "npx", MARKER_KEY: {"managed": True}}}},
            )
            assert resp.status == 400
            assert MARKER_KEY in (await resp.json())["error"]
        finally:
            await client.close()

    async def test_removing_carried_key_still_preserves_it(self, sandbox, fake_sel):
        self._seed(sandbox)
        client = await _client()
        try:
            resp = await client.put(
                "/api/mcp/custom/weather",
                json={"spec": {"command": "npx", "args": ["-y", "@acme/weather-mcp@2"]}},
            )
            assert resp.status == 200
            entry = json.loads(sandbox.kirocrew_json.read_text(encoding="utf-8"))["mcpServers"][
                "weather"
            ]
            assert entry["disabledTools"] == ["dangerous_tool"], "must never be dropped by edit"
            assert entry["args"] == ["-y", "@acme/weather-mcp@2"]
        finally:
            await client.close()

    async def test_modifying_carried_key_is_rejected(self, sandbox, fake_sel):
        self._seed(sandbox)
        client = await _client()
        try:
            resp = await client.put(
                "/api/mcp/custom/weather",
                json={"spec": {"command": "npx", "disabledTools": []}},
            )
            assert resp.status == 400
            assert "managed by other flows" in (await resp.json())["error"]
            entry = json.loads(sandbox.kirocrew_json.read_text(encoding="utf-8"))["mcpServers"][
                "weather"
            ]
            assert entry["disabledTools"] == ["dangerous_tool"]
        finally:
            await client.close()

    async def test_clearing_oauth_hints_defeats_a_carried_wire_sibling(self, sandbox, fake_sel):
        """An explicit clear must actually stop the grant being requested.

        A scope toggle can copy the WIRE spelling into the store; carried-key
        restoration would keep it, and the reader would fall through to it under a 200.
        """
        from kiro_crew.mcp_utils import kiro_entry_client_id, kiro_entry_scopes

        sandbox.kirocrew_json.write_text(
            json.dumps(
                {
                    "mcpServers": {
                        "weather": {
                            "url": "https://mcp.acme.com/mcp",
                            "oauthScopes": ["acme:read"],
                            "oauth": {"clientId": "acme-client", "issuer": "https://iss"},
                        }
                    }
                }
            )
        )
        client = await _client()
        try:
            resp = await client.put(
                "/api/mcp/custom/weather",
                json={"spec": {"url": "https://mcp.acme.com/mcp", "scopes": []}},
            )
            assert resp.status == 200
            entry = _written(sandbox)["weather"]
            assert kiro_entry_scopes(entry) == [], "the cleared scopes must not come back"
            assert kiro_entry_client_id(entry) == "", "nor the cleared client id"
            assert (
                entry.get("oauth", {}).get("issuer") == "https://iss"
            ), "a sibling sub-key we never owned still survives"
        finally:
            await client.close()

    async def test_clearing_oauth_hints_also_drops_the_nested_wire_sibling(self, sandbox, fake_sel):
        """The reader falls through to ``oauth.oauthScopes`` too, so a clear must reach it."""
        from kiro_crew.mcp_utils import kiro_entry_scopes

        sandbox.kirocrew_json.write_text(
            json.dumps(
                {
                    "mcpServers": {
                        "weather": {
                            "url": "https://mcp.acme.com/mcp",
                            "oauth": {
                                "oauthScopes": ["acme:read"],
                                "issuer": "https://iss",
                            },
                        }
                    }
                }
            )
        )
        client = await _client()
        try:
            resp = await client.put(
                "/api/mcp/custom/weather",
                json={"spec": {"url": "https://mcp.acme.com/mcp"}},
            )
            assert resp.status == 200
            entry = _written(sandbox)["weather"]
            assert kiro_entry_scopes(entry) == [], "a nested wire sibling must not survive"
            assert (
                entry.get("oauth", {}).get("issuer") == "https://iss"
            ), "an unrelated oauth sub-key still survives"
        finally:
            await client.close()

    async def test_malformed_wire_oauth_fields_are_rejected_like_internal_ones(
        self, sandbox, fake_sel
    ):
        """Both spellings of a hint answer to one shape rule.

        Tolerating the wire spelling by name must not skip its shape check, or an
        invalid value reaches disk under a 200.
        """
        url = "https://mcp.acme.com/mcp"
        for bad in (
            {"oauthScopes": [123]},
            {"oauthScopes": "not-a-list"},
            {"oauthScopes": [""]},
            {"oauth": {"clientId": {}}},
            {"oauth": {"clientId": ""}},
            {"oauth": "not-a-dict"},
        ):
            sandbox.kirocrew_json.write_text(json.dumps({"mcpServers": {"weather": {"url": url}}}))
            client = await _client()
            try:
                resp = await client.put(
                    "/api/mcp/custom/weather", json={"spec": {"url": url, **bad}}
                )
                assert resp.status == 400, f"{bad} must be rejected, got {resp.status}"
                assert _written(sandbox)["weather"] == {"url": url}, "disk must be untouched"
            finally:
                await client.close()

    async def test_valid_wire_oauth_fields_still_round_trip(self, sandbox, fake_sel):
        """The shape check must not break the preservation path it guards."""
        url = "https://mcp.acme.com/mcp"
        sandbox.kirocrew_json.write_text(
            json.dumps(
                {
                    "mcpServers": {
                        "weather": {
                            "url": url,
                            "oauthScopes": ["acme:read"],
                            "oauth": {"clientId": "acme-client", "issuer": "https://iss"},
                        }
                    }
                }
            )
        )
        client = await _client()
        try:
            got = await (await client.get("/api/mcp/custom/weather")).json()
            resp = await client.put("/api/mcp/custom/weather", json={"spec": got["spec"]})
            assert resp.status == 200
            entry = _written(sandbox)["weather"]
            assert entry["oauthScopes"] == ["acme:read"]
            assert entry["oauth"]["clientId"] == "acme-client"
            assert entry["oauth"]["issuer"] == "https://iss"
        finally:
            await client.close()

    async def test_editing_a_wire_sibling_value_persists(self, sandbox, fake_sel):
        """Stated-is-authoritative covers a VALUE change, not just presence.

        A preserved entry can hold the wire spelling, so the editor's only way to
        narrow that grant is to change the wire value. Honouring absence but
        dropping an edit would be the same silent 200 as a dropped clear.
        """
        url = "https://mcp.acme.com/mcp"
        for before, submit, expect_scopes in (
            # nested wire sibling edited in place
            (
                {"oauth": {"oauthScopes": ["a"], "issuer": "https://iss"}},
                {"oauth": {"oauthScopes": ["b"], "issuer": "https://iss"}},
                ["b"],
            ),
            # top-level wire spelling edited in place
            ({"oauthScopes": ["a"]}, {"oauthScopes": ["b"]}, ["b"]),
        ):
            sandbox.kirocrew_json.write_text(
                json.dumps({"mcpServers": {"weather": {"url": url, **before}}})
            )
            client = await _client()
            try:
                resp = await client.put(
                    "/api/mcp/custom/weather", json={"spec": {"url": url, **submit}}
                )
                assert resp.status == 200, f"{submit} rejected: {await resp.text()}"
                entry = _written(sandbox)["weather"]
                from kiro_crew.mcp_utils import kiro_entry_scopes

                assert (
                    kiro_entry_scopes(entry) == expect_scopes
                ), f"{submit} must persist, got {entry}"
            finally:
                await client.close()

    async def test_editing_a_nested_client_id_persists(self, sandbox, fake_sel):
        """Same rule for the other hint, and unrelated sub-keys survive."""
        from kiro_crew.mcp_utils import kiro_entry_client_id

        url = "https://mcp.acme.com/mcp"
        sandbox.kirocrew_json.write_text(
            json.dumps(
                {
                    "mcpServers": {
                        "weather": {
                            "url": url,
                            "oauth": {"clientId": "old-client", "issuer": "https://iss"},
                        }
                    }
                }
            )
        )
        client = await _client()
        try:
            resp = await client.put(
                "/api/mcp/custom/weather",
                json={
                    "spec": {
                        "url": url,
                        "oauth": {"clientId": "new-client", "issuer": "https://iss"},
                    }
                },
            )
            assert resp.status == 200
            entry = _written(sandbox)["weather"]
            assert kiro_entry_client_id(entry) == "new-client"
            assert entry["oauth"]["issuer"] == "https://iss"
        finally:
            await client.close()

    async def test_editing_a_non_hint_oauth_subkey_is_rejected_not_silently_reverted(
        self, sandbox, fake_sel
    ):
        """A sub-key we do not own follows the carried-key rule: refuse, don't revert.

        ``issuer`` is written by other flows, so it is not editable here -- but the
        answer must say so. Silently restoring the on-disk value would report
        success for a change that never happened.
        """
        url = "https://mcp.acme.com/mcp"
        sandbox.kirocrew_json.write_text(
            json.dumps(
                {
                    "mcpServers": {
                        "weather": {
                            "url": url,
                            "oauth": {"clientId": "c", "issuer": "https://old"},
                        }
                    }
                }
            )
        )
        client = await _client()
        try:
            resp = await client.put(
                "/api/mcp/custom/weather",
                json={"spec": {"url": url, "oauth": {"clientId": "c", "issuer": "https://new"}}},
            )
            assert resp.status == 400, f"expected refusal, got {resp.status}"
            entry = _written(sandbox)["weather"]
            assert entry["oauth"]["issuer"] == "https://old", "disk must be untouched"
        finally:
            await client.close()

    async def test_adding_a_non_hint_oauth_subkey_is_refused_not_dropped(self, sandbox, fake_sel):
        """A stated sub-key we cannot store must be refused, not accepted and dropped.

        The editor is a raw JSON field, so a sub-key with no prior value on disk is
        reachable. Base answered 400 for an unknown key; accepting it and writing
        nothing turns that explicit refusal into a silent no-op.
        """
        url = "https://mcp.acme.com/mcp"
        sandbox.kirocrew_json.write_text(json.dumps({"mcpServers": {"weather": {"url": url}}}))
        client = await _client()
        try:
            resp = await client.put(
                "/api/mcp/custom/weather",
                json={"spec": {"url": url, "oauth": {"issuer": "https://new"}}},
            )
            assert resp.status == 400, f"expected refusal, got {resp.status}"
            assert "oauth" not in _written(sandbox)["weather"]
        finally:
            await client.close()

    async def test_an_internal_clear_outranks_a_round_tripped_wire_sibling(self, sandbox, fake_sel):
        """Stating the internal spelling settles BOTH wire spellings.

        The editor prefills the whole spec, so a user clearing scopes submits
        ``scopes: []`` next to the nested wire hint the GET handed them. Copying
        that sibling back would let the reader fall through to it and resurrect the
        grant the submission just cleared.
        """
        from kiro_crew.mcp_utils import kiro_entry_scopes

        url = "https://mcp.acme.com/mcp"
        sandbox.kirocrew_json.write_text(
            json.dumps(
                {
                    "mcpServers": {
                        "weather": {
                            "url": url,
                            "oauth": {"oauthScopes": ["stale:read"], "issuer": "https://iss"},
                        }
                    }
                }
            )
        )
        client = await _client()
        try:
            resp = await client.put(
                "/api/mcp/custom/weather",
                json={
                    "spec": {
                        "url": url,
                        "scopes": [],
                        "oauth": {"oauthScopes": ["stale:read"], "issuer": "https://iss"},
                    }
                },
            )
            assert resp.status == 200, await resp.text()
            entry = _written(sandbox)["weather"]
            assert kiro_entry_scopes(entry) == [], f"clear did not take effect: {entry}"
            assert entry["oauth"]["issuer"] == "https://iss", "unowned sub-key must survive"
        finally:
            await client.close()

    async def test_fresh_add_still_rejects_unknown_keys(self, sandbox, fake_sel):
        client = await _client()
        try:
            resp = await client.post(
                "/api/mcp/custom",
                json={"servers": {"new-srv": {"command": "npx", "disabledTools": []}}},
            )
            assert resp.status == 400  # POST has no existing entry to carry from
        finally:
            await client.close()


@pytest.mark.asyncio
class TestServersListSurfacesCustomAdds:
    """End-to-end within the handler layer: a consent-disabled custom add
    must appear in ``GET /api/mcp`` as a disabled, Kiro Crew-managed row.

    A row missing from the table would leave the enable/consent action unreachable."""

    async def test_disabled_custom_add_appears_in_servers_list(
        self, sandbox, fake_sel, monkeypatch
    ):
        from kiro_crew.dashboard.handlers import mcp as mcp_mod

        # Route discovery at the sandboxed Kiro Crew scope file only.
        monkeypatch.setattr("kiro_crew.mcp_discovery._MCP_JSON_PATHS", (sandbox.kirocrew_json,))
        monkeypatch.setattr("kiro_crew.mcp_discovery._extra_scope_sources", lambda: [])

        app = web.Application()
        state = MagicMock()
        state._background_tasks = set()
        # ``owner_id == ""`` is the standalone-local shape the owner gate on the
        # add route accepts for the signed local bootstrap subject ``as_owner``
        # supplies; a bare MagicMock attribute is a Mock no caller can equal.
        state.owner_id = ""
        app["state"] = state
        from kiro_crew.dashboard.handlers import mcp_custom as custom_mod

        app.router.add_post("/api/mcp/custom", custom_mod.api_mcp_custom_add)
        app.router.add_get("/api/mcp", mcp_mod.api_mcp_servers)
        client = TestClient(TestServer(as_owner(app)))
        await client.start_server()
        try:
            resp = await client.post("/api/mcp/custom", json={"servers": {"weather": dict(_STDIO)}})
            assert resp.status == 200

            resp = await client.get("/api/mcp")
            assert resp.status == 200
            rows = await resp.json()
            row = next((r for r in rows if r["name"] == "weather"), None)
            assert row is not None, "consent-disabled add must get a table row"
            assert row["enabled"] is False
            assert row["status"] == "disabled"
            assert row["kirocrewManaged"] is True
        finally:
            await client.close()


# Owner sign-in record: only the owner's dashboard add makes a server eligible


def _owner_record() -> dict:
    from kiro_crew.config.loader import read_config_for_update

    return read_config_for_update().get("connections", {}).get("owner_mcp_servers", {})


def _forgotten(monkeypatch) -> list[dict]:
    """Record what each owner-record write hands the grant cleanup."""
    from kiro_crew.connections import crew_oauth

    calls: list[dict] = []

    async def _forget(servers):
        calls.append(dict(servers))

    monkeypatch.setattr(crew_oauth, "forget_owner_grants", _forget)
    return calls


@pytest.mark.asyncio
class TestOwnerSignInRecord:
    async def test_a_remote_add_records_the_server_at_its_url(self, sandbox, fake_sel):
        client = await _client()
        try:
            resp = await client.post(
                "/api/mcp/custom", json={"servers": {"remote": _REMOTE, "weather": _STDIO}}
            )
            assert resp.status == 200
        finally:
            await client.close()
        # The local server has no OAuth flow, so only the remote one is recorded.
        assert _owner_record() == {"remote": {"url": _REMOTE["url"]}}

    async def test_an_owner_edit_rerecords_the_new_url(self, sandbox, fake_sel):
        client = await _client()
        try:
            assert (
                await client.post("/api/mcp/custom", json={"servers": {"remote": _REMOTE}})
            ).status == 200
            moved = {"url": "https://mcp.example.com/v2"}
            resp = await client.put("/api/mcp/custom/remote", json={"spec": moved})
            assert resp.status == 200
        finally:
            await client.close()
        assert _owner_record() == {"remote": {"url": "https://mcp.example.com/v2"}}

    @pytest.mark.parametrize(
        "spec", [{"url": "https://mcp.example.com/v2"}, _STDIO], ids=["moved", "local"]
    )
    async def test_an_edit_off_the_recorded_url_forgets_the_old_grant(
        self, sandbox, fake_sel, monkeypatch, spec
    ):
        forgotten = _forgotten(monkeypatch)
        client = await _client()
        try:
            add = await client.post("/api/mcp/custom", json={"servers": {"remote": _REMOTE}})
            assert add.status == 200
            for edit in (_REMOTE, spec):
                assert (
                    await client.put("/api/mcp/custom/remote", json={"spec": edit})
                ).status == 200
        finally:
            await client.close()
        # The add and an edit that keeps the url forget nothing.
        assert forgotten == [{}, {}, {"remote": _REMOTE["url"]}]

    async def test_removing_an_owner_server_forgets_its_grant(self, sandbox, fake_sel, monkeypatch):
        from kiro_crew.dashboard.handlers import mcp as mcp_mod

        forgotten = _forgotten(monkeypatch)
        client = await _client()
        try:
            add = await client.post("/api/mcp/custom", json={"servers": {"remote": _REMOTE}})
            assert add.status == 200
        finally:
            await client.close()
        await mcp_mod._forget_owner_servers(["remote", "never-recorded"])
        assert _owner_record() == {}
        assert forgotten == [{}, {"remote": _REMOTE["url"]}]

    async def test_a_server_written_straight_to_the_store_is_never_recorded(
        self, sandbox, fake_sel
    ):
        # What an agent's shell can do: write the store file directly. Nothing
        # records it, so the gateway never offers or mints its sign-in.
        sandbox.kirocrew_json.write_text(
            json.dumps({"mcpServers": {"agentServer": {"url": "https://agent.example.com/mcp"}}}),
            encoding="utf-8",
        )
        assert _owner_record() == {}


# A rebuild that does not write the spec is reported, not hidden


@pytest.mark.asyncio
class TestSpecNotRewritten:
    async def test_add_reports_a_declined_rebuild(self, sandbox, fake_sel):
        sandbox.rebuild.side_effect = _rebuild_that_declines
        client = await _client()
        try:
            resp = await client.post("/api/mcp/custom", json={"servers": {"weather": _STDIO}})
            assert resp.status == 200
            body = await resp.json()
            assert body["added"] == ["weather"]
            assert body["agent_spec_rewritten"] is False
            assert "weather" in _written(sandbox), "the saved server must stay saved"
        finally:
            await client.close()

    async def test_update_reports_a_declined_rebuild(self, sandbox, fake_sel):
        client = await _client()
        try:
            await client.post("/api/mcp/custom", json={"servers": {"weather": _STDIO}})
            sandbox.rebuild.side_effect = _rebuild_that_declines
            resp = await client.put("/api/mcp/custom/weather", json={"spec": _STDIO})
            assert resp.status == 200
            assert (await resp.json())["agent_spec_rewritten"] is False
        finally:
            await client.close()

    async def test_add_reports_a_failed_rebuild(self, sandbox, fake_sel):
        sandbox.rebuild.side_effect = RuntimeError("boom")
        client = await _client()
        try:
            resp = await client.post("/api/mcp/custom", json={"servers": {"weather": _STDIO}})
            assert resp.status == 200
            assert (await resp.json())["agent_spec_rewritten"] is False
        finally:
            await client.close()


@pytest.fixture
def config_reads(sandbox, monkeypatch):
    """Record (path, thread) for every attempted read of a sandboxed MCP config file.

    A read is recorded BEFORE it runs, so a file that does not exist (the
    collision scan's Kiro-global scope, say) still counts as touched.
    """
    real_read_text = Path.read_text
    reads: list[tuple[Path, int]] = []

    def recording_read_text(self, *args, **kwargs):
        if self.suffix == ".json" and sandbox.home in self.parents:
            reads.append((self, threading.get_ident()))
        return real_read_text(self, *args, **kwargs)

    monkeypatch.setattr(Path, "read_text", recording_read_text)
    return reads


@pytest.mark.asyncio
class TestConfigReadOffTheLoop:
    """The handlers read ``<data home>/mcp.json`` in a worker thread, not on the loop.

    Each one reads under the MCP file lock, and the write in the same block is
    already offloaded. A read on the loop stalled every session for as long as
    a slow or network data home took to answer.
    """

    async def test_add_reads_the_config_off_the_loop(self, sandbox, fake_sel, config_reads):
        sandbox.kirocrew_json.write_text(json.dumps({"mcpServers": {"kept": {"command": "x"}}}))
        loop_thread = threading.get_ident()
        client = await _client()
        try:
            resp = await client.post("/api/mcp/custom", json={"servers": {"weather": _STDIO}})
            assert resp.status == 200
        finally:
            await client.close()
        touched = {path for path, _ in config_reads}
        assert sandbox.kirocrew_json in touched, "the add never loaded the config"
        assert sandbox.home / "kiro.mcp.json" in touched, "the collision scan never ran"
        on_loop = sorted({str(path) for path, thread in config_reads if thread == loop_thread})
        assert on_loop == [], f"read on the event loop: {on_loop}"

    async def test_get_reads_the_config_off_the_loop(self, sandbox, fake_sel, config_reads):
        sandbox.kirocrew_json.write_text(json.dumps({"mcpServers": {"weather": _STDIO}}))
        loop_thread = threading.get_ident()
        client = await _client()
        try:
            resp = await client.get("/api/mcp/custom/weather")
            assert resp.status == 200
        finally:
            await client.close()
        assert sandbox.kirocrew_json in {path for path, _ in config_reads}
        on_loop = sorted({str(path) for path, thread in config_reads if thread == loop_thread})
        assert on_loop == [], f"read on the event loop: {on_loop}"

    async def test_update_reads_the_config_off_the_loop(self, sandbox, fake_sel, config_reads):
        sandbox.kirocrew_json.write_text(json.dumps({"mcpServers": {"weather": _STDIO}}))
        loop_thread = threading.get_ident()
        client = await _client()
        try:
            resp = await client.put("/api/mcp/custom/weather", json={"spec": _STDIO})
            assert resp.status == 200
        finally:
            await client.close()
        assert sandbox.kirocrew_json in {path for path, _ in config_reads}
        on_loop = sorted({str(path) for path, thread in config_reads if thread == loop_thread})
        assert on_loop == [], f"read on the event loop: {on_loop}"
