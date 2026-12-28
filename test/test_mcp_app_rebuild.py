"""An MCP App frame can be rebuilt after a reload, a reopened chat or an unattended turn.

The live ``mcp_app_render`` event is sent once over the owner's socket and the browser
keeps it in memory only. The tool row's lead therefore carries a reference to its spool
record (``meta.mcp_app_ref``), and ``POST /api/mcp-apps/rebuild`` returns the same
payload to the owner after the record's claim sidecar names the asking row. The
render-once gate is unchanged: the rebuild never takes or releases a claim.

The turn-level cases drive the real ``_run_chat`` loop through the harness in
``test_mcp_app_absence_marked``; the route cases use ``aiohttp``'s test client with the
owner-identity stand-in ``test_mcp_apps_call_endpoint`` uses.
"""

from __future__ import annotations

import json
import uuid
from pathlib import Path

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from test_mcp_app_absence_marked import (
    _drive,
    _events,
    _events_two_rows,
    _stub_state,
    _tool_rows,
    _write_spool,
)

from kiro_crew import mcp_apps_render
from kiro_crew.dashboard.chat_utils import effective_session_key
from kiro_crew.dashboard.handlers import mcp_apps as mcp_apps_handlers
from kiro_crew.dashboard.instance_pane_relay_route import _pane_route_class
from kiro_crew.dashboard.instance_pane_route_class import PaneRouteClass
from kiro_crew.mcp_gateway.backend import MCP_APPS_ENV_FLAG

REF_KEY = "mcp_app_ref"


@pytest.fixture()
def spool(tmp_path, monkeypatch):
    d = tmp_path / "mcp-apps"
    d.mkdir()
    monkeypatch.setenv("KIROCREW_MCP_APPS_SPOOL", str(d))
    return d


class TestTheLeadRowCarriesTheReference:
    @pytest.mark.asyncio
    async def test_the_lead_row_names_its_record(self, tmp_path, spool):
        state = _stub_state(tmp_path)
        slot = state.get_or_create_slot("ref-lead")
        slot._titled = True
        sid = uuid.uuid4().hex
        _write_spool(spool, sid, effective_session_key(slot))

        await _drive(state, slot, _events_two_rows(f"[kirocrew-mcp-app:{sid}]"))

        rows = _tool_rows(slot)
        leads = [r for r in rows if r["meta"].get("mcp_app_lead") is True]
        assert len(leads) == 1
        assert leads[0]["meta"][REF_KEY] == {"spool_id": sid}
        # Only the lead: a sibling row of the same call draws nothing.
        assert all(REF_KEY not in r["meta"] for r in rows if r is not leads[0])

    @pytest.mark.asyncio
    async def test_an_unattended_turn_still_writes_the_reference(self, tmp_path, spool):
        """The case this exists for: no owner socket, so nobody got the frame."""
        state = _stub_state(tmp_path)
        del state.broadcast_ws_owners  # the real method, with no owner socket attached
        slot = state.get_or_create_slot("ref-unattended")
        slot._titled = True
        sid = uuid.uuid4().hex
        _write_spool(spool, sid, effective_session_key(slot))

        await _drive(state, slot, _events(f"[kirocrew-mcp-app:{sid}]"))

        leads = [r for r in _tool_rows(slot) if r["meta"].get("mcp_app_lead") is True]
        assert [r["meta"].get(REF_KEY) for r in leads] == [{"spool_id": sid}]

    @pytest.mark.asyncio
    async def test_the_live_patch_carries_the_reference(self, tmp_path, spool):
        state = _stub_state(tmp_path)
        slot = state.get_or_create_slot("ref-patch")
        slot._titled = True
        sid = uuid.uuid4().hex
        _write_spool(spool, sid, effective_session_key(slot))

        await _drive(state, slot, _events(f"[kirocrew-mcp-app:{sid}]"))

        patches = [
            c.args[1]["meta"]
            for c in state.broadcast_ws.call_args_list
            if c.args
            and c.args[0] == "chat_message_update"
            and (c.args[1].get("meta") or {}).get("mcp_app_lead")
        ]
        assert patches == [{"mcp_app": True, "mcp_app_lead": True, REF_KEY: {"spool_id": sid}}]

    @pytest.mark.asyncio
    async def test_a_foreign_marker_writes_no_reference(self, tmp_path, spool):
        state = _stub_state(tmp_path)
        slot = state.get_or_create_slot("ref-foreign")
        slot._titled = True
        sid = uuid.uuid4().hex
        _write_spool(spool, sid, "dashboard:someone-else")

        await _drive(state, slot, _events(f"[kirocrew-mcp-app:{sid}]"))

        assert all(REF_KEY not in r["meta"] for r in _tool_rows(slot))


def _record(spool: Path, sid: str, session_key: str) -> dict:
    payload = {
        "schema": mcp_apps_render.SPOOL_SCHEMA_VERSION,
        "server": "excalidraw",
        "tool": "create_view",
        "html": "<h1>diagram</h1>",
        "csp": "default-src 'none'",
        "permissions": [],
        "session_key": session_key,
        "callback_secret": "s" * 32,
        "tool_input": {"title": "A to B"},
        "result_content": [{"type": "text", "text": "done"}],
    }
    (spool / f"{sid}.json").write_text(json.dumps(payload), encoding="utf-8")
    return payload


def _claim(spool: Path, sid: str, body: object) -> None:
    raw = body if isinstance(body, str) else json.dumps(body)
    (spool / f"{sid}.rendered").write_text(raw, encoding="utf-8")


class TestRebuildFrame:
    """``rebuild_frame`` answers only for the row the claim names."""

    def test_the_claimed_row_gets_the_live_payload(self, spool):
        sid = uuid.uuid4().hex
        record = _record(spool, sid, "dashboard:s1")
        _claim(spool, sid, {"slot_key": "dashboard:s1", "rows": [], "row_ids": ["m-1"]})

        frame = mcp_apps_render.rebuild_frame(record, sid, "dashboard:s1", "m-1")

        assert frame is not None
        assert frame["spool_id"] == sid
        assert frame["html"] == "<h1>diagram</h1>"
        assert frame["callback_secret"] == "s" * 32
        assert frame["tool_input"] == {"title": "A to B"}
        assert frame["server"] == "excalidraw"

    @pytest.mark.parametrize(
        "claim",
        [
            None,  # never claimed: nothing rendered, so nothing to rebuild
            "",  # legacy empty sidecar: names no row
            {"slot_key": "dashboard:s1", "rows": [], "row_ids": ["m-other"]},
            {"slot_key": "dashboard:other", "rows": [], "row_ids": ["m-1"]},
            {"rows": [], "row_ids": ["m-1"]},  # written without a key
            {"slot_key": "dashboard:s1", "rows": ["m-1"], "row_ids": []},  # ts-only
        ],
    )
    def test_anything_else_gets_nothing(self, spool, claim):
        sid = uuid.uuid4().hex
        record = _record(spool, sid, "dashboard:s1")
        if claim is not None:
            _claim(spool, sid, claim)

        assert mcp_apps_render.rebuild_frame(record, sid, "dashboard:s1", "m-1") is None

    def test_the_rebuilt_frame_carries_the_checked_origins(self, spool):
        """As the live send does: the kept lists, never the raw declaration, so a
        dropped entry cannot reach the sandbox-doc mint, which would refuse it."""
        sid = uuid.uuid4().hex
        record = _record(spool, sid, "dashboard:s1")
        record["csp"] = {
            "connectDomains": ["https://api.example.com", "http://plain.example.com"],
            "resourceDomains": ["https://cdn.example.com"],
        }
        _claim(spool, sid, {"slot_key": "dashboard:s1", "rows": [], "row_ids": ["m-1"]})

        frame = mcp_apps_render.rebuild_frame(record, sid, "dashboard:s1", "m-1")

        assert frame is not None
        assert frame["csp"] == {
            "connectDomains": ["https://api.example.com"],
            "resourceDomains": ["https://cdn.example.com"],
            "frameDomains": [],
            "baseUriDomains": [],
        }

    def test_the_rebuild_takes_no_claim(self, spool):
        sid = uuid.uuid4().hex
        record = _record(spool, sid, "dashboard:s1")
        body = {"slot_key": "dashboard:s1", "rows": [], "row_ids": ["m-1"]}
        _claim(spool, sid, body)

        mcp_apps_render.rebuild_frame(record, sid, "dashboard:s1", "m-1")

        assert json.loads((spool / f"{sid}.rendered").read_text(encoding="utf-8")) == body


_OWNER = {"X-Session-Key": "dashboard:s1"}


@pytest.fixture()
def rebuild_client(spool, monkeypatch):
    monkeypatch.setenv(MCP_APPS_ENV_FLAG, "1")

    @web.middleware
    async def _identity(request, handler):
        # Stand-in for the token-auth middleware, as in test_mcp_apps_call_endpoint.
        request["user"] = request.headers.get("X-Test-User", "local-app")
        request["app"] = request.headers.get("X-Test-App", "")
        return await handler(request)

    app = web.Application(middlewares=[_identity])

    class _FakeState:
        _restricted_keys: set = set()
        _slots: dict = {}
        owner_id = ""

    app["state"] = _FakeState()
    app.router.add_post("/api/mcp-apps/rebuild", mcp_apps_handlers.api_mcp_apps_rebuild)
    return lambda: TestClient(TestServer(app))


def _claimed(spool: Path) -> str:
    sid = uuid.uuid4().hex
    _record(spool, sid, "dashboard:s1")
    _claim(spool, sid, {"slot_key": "dashboard:s1", "rows": [], "row_ids": ["m-1"]})
    return sid


class TestTheRebuildRoute:
    @pytest.mark.asyncio
    async def test_the_owner_gets_the_frame(self, rebuild_client, spool):
        sid = _claimed(spool)
        async with rebuild_client() as client:
            resp = await client.post(
                "/api/mcp-apps/rebuild",
                headers=_OWNER,
                json={"spool_id": sid, "mid": "m-1"},
            )
            assert resp.status == 200
            app = (await resp.json())["app"]
        assert app["spool_id"] == sid
        assert app["html"] == "<h1>diagram</h1>"
        assert app["callback_secret"] == "s" * 32

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "headers",
        [
            {"X-Test-User": "someone-else", **_OWNER},
            {"X-Test-App": "some-app", **_OWNER},
        ],
    )
    async def test_a_non_owner_or_an_app_token_is_refused(self, rebuild_client, spool, headers):
        sid = _claimed(spool)
        async with rebuild_client() as client:
            resp = await client.post(
                "/api/mcp-apps/rebuild",
                headers=headers,
                json={"spool_id": sid, "mid": "m-1"},
            )
            assert resp.status == 403
            assert "callback_secret" not in await resp.text()

    @pytest.mark.asyncio
    async def test_a_restricted_session_is_refused(self, rebuild_client, spool):
        sid = _claimed(spool)
        async with rebuild_client() as client:
            client.app["state"]._restricted_keys = {"dashboard:s1"}
            resp = await client.post(
                "/api/mcp-apps/rebuild",
                headers=_OWNER,
                json={"spool_id": sid, "mid": "m-1"},
            )
            assert resp.status == 403

    @pytest.mark.asyncio
    async def test_an_alias_of_a_restricted_session_is_refused(self, rebuild_client, spool):
        """The caller's supplied key is not restricted, but it is a slot alias that
        resolves to the restricted session the record binds: no frame, no secret."""
        from types import SimpleNamespace

        sid = _claimed(spool)
        async with rebuild_client() as client:
            state = client.app["state"]
            state._restricted_keys = {"dashboard:s1"}
            state._slots = {"dashboard:alias": SimpleNamespace(key="s1", linked_session_key="")}
            resp = await client.post(
                "/api/mcp-apps/rebuild",
                headers={"X-Session-Key": "dashboard:alias"},
                json={"spool_id": sid, "mid": "m-1"},
            )
            text = await resp.text()
        assert resp.status == 403
        assert "callback_secret" not in text

    @pytest.mark.asyncio
    async def test_a_cold_audit_log_does_not_block_the_loop(
        self, rebuild_client, spool, monkeypatch
    ):
        """A denial with a cold log writes off the event loop thread."""
        import threading

        from kiro_crew.testing.wait import async_wait_until

        main = threading.get_ident()
        wrote: dict = {}

        class _Cold:
            def log_api_access(self, **kw):
                wrote["thread"] = threading.get_ident()

        monkeypatch.setattr(mcp_apps_handlers, "sel_is_warm", lambda: False, raising=False)
        monkeypatch.setattr(mcp_apps_handlers, "sel", lambda: _Cold(), raising=False)
        monkeypatch.setattr(mcp_apps_handlers, "SecurityEventLog", _Cold)
        sid = _claimed(spool)
        async with rebuild_client() as client:
            resp = await client.post(
                "/api/mcp-apps/rebuild", headers=_OWNER, json={"spool_id": sid, "mid": "m-9"}
            )
            assert resp.status == 404
            await async_wait_until(lambda: "thread" in wrote, describe=lambda: "no audit write")
        assert wrote["thread"] != main

    @pytest.mark.asyncio
    @pytest.mark.parametrize("caller", ["app_token", "guest", "restricted", "relayed_pane"])
    async def test_a_refused_caller_gets_no_secret(self, rebuild_client, spool, caller):
        """RFC D2(a): the secret rides only an owner-authenticated reply. An app token,
        a guest, a restricted session and a relayed remote pane each get a refusal
        whose body carries no ``callback_secret``."""
        sid = _claimed(spool)
        body = {"spool_id": sid, "mid": "m-1"}
        async with rebuild_client() as client:
            if caller == "relayed_pane":
                # The relay refuses before the handler: its own route class for the
                # path is a credential deny, answered with a bare 404 and no body.
                cls = _pane_route_class(client.app.router, "POST", "api/mcp-apps/rebuild")
                assert cls is PaneRouteClass.DENY_CREDENTIAL
                return
            headers = {
                "app_token": {"X-Test-App": "some-app", **_OWNER},
                "guest": {"X-Test-User": "guest-visitor", **_OWNER},
                "restricted": _OWNER,
            }[caller]
            if caller == "restricted":
                client.app["state"]._restricted_keys = {"dashboard:s1"}
            resp = await client.post("/api/mcp-apps/rebuild", headers=headers, json=body)
            text = await resp.text()
            assert resp.status == 403
            assert "s" * 32 not in text
            assert "callback_secret" not in text

    @pytest.mark.asyncio
    async def test_another_session_is_refused(self, rebuild_client, spool):
        sid = _claimed(spool)
        async with rebuild_client() as client:
            resp = await client.post(
                "/api/mcp-apps/rebuild",
                headers={"X-Session-Key": "dashboard:other"},
                json={"spool_id": sid, "mid": "m-1"},
            )
            assert resp.status == 403

    @pytest.mark.asyncio
    async def test_a_row_the_claim_does_not_name_is_not_found(self, rebuild_client, spool):
        sid = _claimed(spool)
        async with rebuild_client() as client:
            resp = await client.post(
                "/api/mcp-apps/rebuild",
                headers=_OWNER,
                json={"spool_id": sid, "mid": "m-9"},
            )
            assert resp.status == 404
            assert (await resp.json())["code"] == "unknown_app"

    @pytest.mark.asyncio
    async def test_a_gone_record_is_not_found(self, rebuild_client, spool):
        async with rebuild_client() as client:
            resp = await client.post(
                "/api/mcp-apps/rebuild",
                headers=_OWNER,
                json={"spool_id": uuid.uuid4().hex, "mid": "m-1"},
            )
            assert resp.status == 404

    @pytest.mark.asyncio
    async def test_an_expired_record_is_not_audited_as_a_denial(
        self, rebuild_client, spool, monkeypatch
    ):
        """Opening an old chat asks for every app row in it; a record past its
        TTL is routine, so it must not fill the security log with denials."""
        audited: list[str] = []
        monkeypatch.setattr(mcp_apps_handlers, "_audit_denied", lambda op, s, r: audited.append(r))
        async with rebuild_client() as client:
            resp = await client.post(
                "/api/mcp-apps/rebuild",
                headers=_OWNER,
                json={"spool_id": uuid.uuid4().hex, "mid": "m-1"},
            )
            assert resp.status == 404
        assert audited == []

    @pytest.mark.asyncio
    async def test_a_row_the_claim_does_not_name_is_audited(
        self, rebuild_client, spool, monkeypatch
    ):
        audited: list[str] = []
        monkeypatch.setattr(mcp_apps_handlers, "_audit_denied", lambda op, s, r: audited.append(r))
        sid = _claimed(spool)
        async with rebuild_client() as client:
            resp = await client.post(
                "/api/mcp-apps/rebuild", headers=_OWNER, json={"spool_id": sid, "mid": "m-9"}
            )
            assert resp.status == 404
        assert [r.split(" ")[0] for r in audited] == ["row_not_claimed"]

    @pytest.mark.asyncio
    async def test_a_record_with_no_session_binding_is_not_rebuilt(self, rebuild_client, spool):
        sid = uuid.uuid4().hex
        _record(spool, sid, "")
        _claim(spool, sid, {"slot_key": "dashboard:s1", "rows": [], "row_ids": ["m-1"]})
        async with rebuild_client() as client:
            resp = await client.post(
                "/api/mcp-apps/rebuild",
                headers=_OWNER,
                json={"spool_id": sid, "mid": "m-1"},
            )
            assert resp.status == 404

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "body",
        [
            {"spool_id": "../etc", "mid": "m-1"},
            {"spool_id": uuid.uuid4().hex},
            {"spool_id": uuid.uuid4().hex, "mid": "x" * 200},
            {"spool_id": uuid.uuid4().hex, "mid": 3},
        ],
    )
    async def test_a_malformed_body_is_refused(self, rebuild_client, spool, body):
        async with rebuild_client() as client:
            resp = await client.post("/api/mcp-apps/rebuild", headers=_OWNER, json=body)
            assert resp.status == 400
