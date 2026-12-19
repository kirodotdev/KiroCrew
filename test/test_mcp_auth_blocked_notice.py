"""A chat names the MCP servers that wait for a client secret or the organization sign-in.

KAS reports both as a failed server with ``failedAuthorization: false``
(``errorCode: client_secret_required``; ``enterpriseAuthorization.reason``
``idp-*``), so the sign-in row never names them. The session's MCP report keeps
each server's kind (``mcp_report_bound.blocked_on``) and
``chat_runner._notice_mcp_auth_blocked`` draws one row per kind, naming each server
once per chat. A row never carries the client id or the issuer the host reported.
"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest

from kiro_crew.acp.kas_client_secret import client_credentials_names
from kiro_crew.acp.mcp_report_bound import (
    BLOCKED_CLIENT_SECRET,
    BLOCKED_ORGANIZATION,
    blocked_on,
    read_status_snapshot,
)
from kiro_crew.acp.mcp_session_report import McpSessionReport
from kiro_crew.acp.types import METHOD_KAS_MCP_STATUS, JsonRpcMessage
from kiro_crew.agent_sdk.capabilities import capabilities_for
from kiro_crew.dashboard import chat_runner

_CLIENT_ID = "placeholder-client-id"
_ISSUER = "https://auth.example.com"


def _secret_entry(name: str = "billing") -> dict[str, Any]:
    return {
        "name": name,
        "status": "failed",
        "failedAuthorization": False,
        "errorCode": "client_secret_required",
        "clientId": _CLIENT_ID,
        "authorizationServer": _ISSUER,
        "errorMessage": f"Store the client secret for the authorization server {_ISSUER}.",
    }


def _org_entry(name: str = "linear", reason: str = "idp-sign-in-required") -> dict[str, Any]:
    return {
        "name": name,
        "status": "failed",
        "failedAuthorization": False,
        "enterpriseAuthorization": {"reason": reason},
        "errorMessage": "Organization sign-in required.",
    }


def _status(*servers: dict[str, Any], idp: dict[str, Any] | None = None) -> JsonRpcMessage:
    params: dict[str, Any] = {"sessionId": "s1", "servers": list(servers)}
    if idp is not None:
        params["identityProvider"] = idp
    return JsonRpcMessage(method=METHOD_KAS_MCP_STATUS, params=params)


@pytest.fixture
def rows(monkeypatch: pytest.MonkeyPatch) -> list[dict[str, Any]]:
    seen: list[dict[str, Any]] = []
    monkeypatch.setattr(
        chat_runner,
        "append_and_surface",
        lambda state, slot, role, text, cls="", **kw: seen.append(
            {"role": role, "text": text, "cls": cls, "meta": kw.get("meta")}
        ),
    )
    return seen


def _slot(*messages: dict[str, Any]) -> SimpleNamespace:
    return SimpleNamespace(
        _mcp_sign_in_notice_shown=False,
        messages=list(messages),
        key="chat-1",
        _origin="user",
        _app="",
        mode="",
        _created_by="",
    )


def _notice(state: Any, slot: Any, payload: Any) -> None:
    """Draw the rows the way the report publisher does: names redacted first."""
    chat_runner._notice_mcp_auth_blocked(state, slot, *chat_runner._redacted_auth_blocked(payload))


def test_the_notice_reads_the_report_kinds_by_their_wire_values():
    from kiro_crew.dashboard.chat_turn import mcp_auth_blocked_notice as owner

    assert owner.BLOCKED_CLIENT_SECRET == BLOCKED_CLIENT_SECRET
    assert owner.BLOCKED_ORGANIZATION == BLOCKED_ORGANIZATION


class TestBlockedOn:
    def test_a_client_secret_refusal(self):
        assert blocked_on(_secret_entry()) == BLOCKED_CLIENT_SECRET

    @pytest.mark.parametrize(
        "reason", ["idp-not-configured", "idp-sign-in-required", "idp-session-expired"]
    )
    def test_an_organization_sign_in(self, reason):
        assert blocked_on(_org_entry(reason=reason)) == BLOCKED_ORGANIZATION

    @pytest.mark.parametrize("reason", ["denied", "unsupported", "failed", None])
    def test_other_enterprise_failures_name_no_action(self, reason):
        assert blocked_on(_org_entry(reason=reason)) == ""

    @pytest.mark.parametrize("status", ["connected", "connecting", "disabled"])
    def test_only_a_failed_entry_waits(self, status):
        assert blocked_on({**_secret_entry(), "status": status}) == ""

    @pytest.mark.parametrize("entry", [None, [], "x", {"status": "failed", "errorCode": 3}])
    def test_a_malformed_entry_waits_for_nothing(self, entry):
        assert blocked_on(entry) == ""


class TestSnapshot:
    def _read(self, params: Any, cap: int = 10):
        return read_status_snapshot(
            params,
            cap=cap,
            dropped_fields=(),
            clean_name=lambda t: t[:64],
            clean_error=lambda t: t[:200],
        )

    def test_the_last_entry_of_a_server_decides(self):
        snap = self._read(
            {"servers": [_secret_entry(), {"name": "billing", "status": "connected"}]}
        )
        assert snap.blocked == {}
        snap = self._read(
            {"servers": [{"name": "billing", "status": "connected"}, _secret_entry()]}
        )
        assert snap.blocked == {"billing": BLOCKED_CLIENT_SECRET}

    def test_a_server_past_the_cap_is_not_read(self):
        snap = self._read({"servers": [_secret_entry("a"), _secret_entry("b")]}, cap=1)
        assert snap.blocked == {"a": BLOCKED_CLIENT_SECRET}

    def test_the_identity_provider_display_name(self):
        idp = {"state": "signed-out", "issuer": _ISSUER, "displayName": "Acme SSO"}
        snap = self._read({"servers": [], "identityProvider": idp})
        assert snap.identity_provider == "Acme SSO"
        assert (
            self._read({"servers": [], "identityProvider": {"state": "x"}}).identity_provider == ""
        )


class TestClientCredentials:
    def test_the_sent_entry_names_its_client_credentials_servers(self):
        agents = [
            {"id": "other", "mcpServers": {"x": {"oauth": {"mode": "client-credentials"}}}},
            {
                "id": "kirocrew",
                "mcpServers": {
                    "billing": {
                        "url": "https://b.example.com",
                        "oauth": {"mode": "client-credentials"},
                    },
                    "crm": {"url": "https://c.example.com", "oauth": {"clientId": "x"}},
                    "docs": {"url": "https://d.example.com", "oauth": {"mode": "browser"}},
                    "odd": "not a spec",
                },
            },
        ]
        assert client_credentials_names(agents, "kirocrew") == ("billing",)
        assert client_credentials_names(agents, "missing") == ()
        assert client_credentials_names(None, "kirocrew") == ()

    def test_the_payload_names_only_the_blocked_ones_and_a_new_session_forgets_them(self):
        report = McpSessionReport()
        report.begin_session([])
        report.record_client_credentials(["billing", "quiet", 3])
        assert "client_credentials" not in (report.payload() or {})
        report.record_frame(_status(_secret_entry()), owned=True)
        assert (report.payload() or {})["client_credentials"] == ["billing"]
        report.begin_session([])
        report.record_frame(_status(_secret_entry()), owned=True)
        assert "client_credentials" not in (report.payload() or {})


class TestReport:
    def test_the_payload_carries_the_kinds_only_once_the_host_names_one(self):
        report = McpSessionReport()
        report.begin_session([])
        payload = report.payload() or {}
        assert "blocked" not in payload and "identity_provider" not in payload
        assert report.record_frame(_status(_secret_entry(), _org_entry()), owned=True)
        payload = report.payload() or {}
        assert payload["blocked"] == {
            "billing": BLOCKED_CLIENT_SECRET,
            "linear": BLOCKED_ORGANIZATION,
        }
        assert _CLIENT_ID not in repr(payload["blocked"])

    def test_a_new_session_forgets_them(self):
        report = McpSessionReport()
        report.record_frame(_status(_secret_entry(), idp={"displayName": "Acme"}), owned=True)
        report.begin_session([])
        payload = report.payload() or {}
        assert "blocked" not in payload and "identity_provider" not in payload

    def test_a_change_of_kind_alone_is_a_change(self):
        report = McpSessionReport()
        report.record_frame(_status(_org_entry(reason="denied")), owned=True)
        assert report.record_frame(_status(_org_entry()), owned=True)


class TestNotice:
    def test_one_server_waiting_for_its_client_secret(self, rows):
        _notice(SimpleNamespace(), _slot(), {"blocked": {"billing": BLOCKED_CLIENT_SECRET}})
        [row] = rows
        assert row["role"] == "notice" and row["cls"] == "msg msg-warn"
        assert row["meta"] == {
            "kind": "mcp_client_secret_needed",
            "servers": ["billing"],
            "more": 0,
            # The dashboard draws the token's copy in the reader's language.
            "notice": "mcp_client_secret_needed_single",
            "notice_args": {"servers": '["billing"]', "more": 0},
        }
        # A public client (PKCE, no secret) is refused the same way, so the row
        # hedges like the engine's own message.
        assert row["text"].startswith(
            "⚠ billing is not connected: the authorization server refused its OAuth client."
        )
        assert "For a confidential client, add its secret" in row["text"]
        assert "check the client is allowed this sign-in flow" in row["text"]
        assert "needs a client secret" not in row["text"]
        # A paragraph is not a notice: the row stays within the UI copy cap.
        assert len(row["text"].split()) <= 41

    def test_a_client_credentials_server_is_told_plainly(self, rows):
        payload = {"blocked": {"billing": BLOCKED_CLIENT_SECRET}, "client_credentials": ["billing"]}
        _notice(SimpleNamespace(), _slot(), payload)
        [row] = rows
        assert row["meta"]["kind"] == "mcp_client_secret_needed"
        assert row["meta"]["notice"] == "mcp_client_credentials_secret_needed_single"
        assert "Its OAuth client needs a client secret" in row["text"]
        assert "Add it on the server's row under MCP Servers" in row["text"]
        assert "confidential" not in row["text"]

    def test_client_credentials_servers_get_their_own_row(self, rows):
        payload = {
            "blocked": {"billing": BLOCKED_CLIENT_SECRET, "crm": BLOCKED_CLIENT_SECRET},
            "client_credentials": ["billing"],
        }
        _notice(SimpleNamespace(), _slot(), payload)
        assert [(r["meta"]["notice"], r["meta"]["servers"]) for r in rows] == [
            ("mcp_client_credentials_secret_needed_single", ["billing"]),
            ("mcp_client_secret_needed_single", ["crm"]),
        ]
        # Both rows are the one kind, so a later publish names neither again.
        told = [{"role": "notice", "meta": r["meta"]} for r in rows]
        rows.clear()
        _notice(SimpleNamespace(), _slot(*told), payload)
        assert rows == []

    @pytest.mark.parametrize("plain", [None, "billing", [3], {"billing": 1}])
    def test_a_malformed_client_credentials_list_keeps_the_hedged_row(self, rows, plain):
        payload = {"blocked": {"billing": BLOCKED_CLIENT_SECRET}, "client_credentials": plain}
        _notice(SimpleNamespace(), _slot(), payload)
        [row] = rows
        assert row["meta"]["notice"] == "mcp_client_secret_needed_single"

    def test_organization_rows_name_the_identity_provider(self, rows):
        payload = {
            "blocked": {"linear": BLOCKED_ORGANIZATION, "aws": BLOCKED_ORGANIZATION},
            "identity_provider": "Acme SSO",
        }
        _notice(SimpleNamespace(), _slot(), payload)
        [row] = rows
        assert row["meta"]["kind"] == "mcp_organization_sign_in_needed"
        assert row["meta"]["servers"] == ["linear", "aws"]
        assert "These MCP servers you added are not connected: linear and aws." in row["text"]
        assert "(Acme SSO)" in row["text"]
        assert row["meta"]["notice"] == "mcp_organization_sign_in_needed_several"
        assert row["meta"]["notice_args"] == {
            "servers": '["linear", "aws"]',
            "more": 0,
            "idp": "Acme SSO",
        }
        # Removing the mode, not setting it to "browser": the MCP Servers row reads a
        # mode-only block as one Crew sends nothing from.
        assert "Sign in to your organization under MCP Servers" in row["text"]

    def test_both_kinds_get_their_own_row(self, rows):
        payload = {"blocked": {"billing": BLOCKED_CLIENT_SECRET, "linear": BLOCKED_ORGANIZATION}}
        _notice(SimpleNamespace(), _slot(), payload)
        assert [r["meta"]["kind"] for r in rows] == [
            "mcp_client_secret_needed",
            "mcp_organization_sign_in_needed",
        ]

    def test_a_server_is_named_once_per_chat(self, rows):
        told = {
            "role": "notice",
            "meta": {"kind": "mcp_client_secret_needed", "servers": ["billing"]},
        }
        payload = {"blocked": {"billing": BLOCKED_CLIENT_SECRET, "crm": BLOCKED_CLIENT_SECRET}}
        _notice(SimpleNamespace(), _slot(told), payload)
        [row] = rows
        assert row["meta"]["servers"] == ["crm"]

    def test_past_five_servers_the_rest_are_counted(self, rows):
        blocked = {f"s{i}": BLOCKED_CLIENT_SECRET for i in range(7)}
        _notice(SimpleNamespace(), _slot(), {"blocked": blocked})
        [row] = rows
        assert row["meta"]["more"] == 2 and len(row["meta"]["servers"]) == 5
        assert "and 2 more" in row["text"]
        # The counted servers are covered too: the next publish draws no second row.
        assert row["meta"]["covered"] == [f"s{i}" for i in range(7)]
        told = {"role": "notice", "meta": row["meta"]}
        rows.clear()
        _notice(SimpleNamespace(), _slot(told), {"blocked": blocked})
        assert rows == []

    @pytest.mark.parametrize(
        "payload", [None, {}, {"blocked": {}}, {"blocked": ["x"]}, {"blocked": {"s": 3}}]
    )
    def test_nothing_waits_nothing_is_drawn(self, rows, payload):
        _notice(SimpleNamespace(), _slot(), payload)
        assert rows == []

    def test_a_credential_shaped_name_is_redacted_before_it_reaches_the_row(self, rows):
        from kiro_crew.testing.synthetic_credentials import github_classic

        planted = github_classic()
        payload = {"blocked": {"ok-server": BLOCKED_CLIENT_SECRET}, "identity_provider": planted}
        payload["blocked"][f"x-{planted}"] = BLOCKED_ORGANIZATION
        _notice(SimpleNamespace(), _slot(), payload)
        assert rows and all(planted not in repr(r) for r in rows)

    def test_publishing_the_report_draws_the_row_without_the_hosts_values(self, rows):
        report = McpSessionReport()
        report.record_frame(_status(_secret_entry()), owned=True)
        slot = _slot()
        slot.set_mcp_report = lambda payload, session_id: False
        provider = SimpleNamespace(
            mcp_session_report=lambda: report, session_id="s1", capabilities=capabilities_for("kas")
        )
        state = SimpleNamespace(
            sessions=SimpleNamespace(get_provider=lambda key: None),
            _mcp_sign_in_notice_servers=set(),
        )
        chat_runner._publish_session_mcp_report(state, slot, provider)
        [row] = [r for r in rows if r["meta"]["kind"] == "mcp_client_secret_needed"]
        assert row["meta"]["servers"] == ["billing"]
        assert _CLIENT_ID not in row["text"] and _ISSUER not in row["text"]
        # The sign-in row does not name it: a message cannot start this sign-in.
        assert not [r for r in rows if r["meta"]["kind"] == "mcp_sign_in_needed"]
