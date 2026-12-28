"""Connect is offered for an app's Connection only where the Connections card can finish it.

Pinned here: :func:`connect_block` answers from one rule (the preview, then the agent
harness, then whether Crew's sign-in serves the configured server); the app row, the
approval and an update's message name that one step instead of Connect or Reconnect;
a Connection call Crew holds no sign-in for answers the same text.
"""

from __future__ import annotations

from typing import Any

import pytest
from test_app_connection_calls import FakeMcp, FakeSeams, _call, approved, mcp  # noqa: F401
from test_connection_call_grant_binding import (
    NOTION,
    READ,
    SLUG,
    _approve,
    _installed,
    _row,
    _stored,
    held,
    home,
)

from kiro_crew.apps import connection_call_grants as grants
from kiro_crew.apps import connection_calls as calls
from kiro_crew.connections import crew_oauth

_ = (held, home)

HARNESS = "Apps can't use Atlassian with OpenCode yet."
NOT_OWNED = "Remove your Atlassian server in MCP Servers, then connect."


@pytest.fixture(autouse=True)
def _chats_on_opencode(_floor_monkeypatch: pytest.MonkeyPatch) -> None:
    _floor_monkeypatch.setattr(crew_oauth, "_chat_backend", lambda: "opencode")


@pytest.mark.parametrize(
    ("enabled", "custody", "manages", "owns", "block"),
    [
        (False, False, False, False, "sign_in_off"),
        (True, False, False, False, "not_owned"),
        (True, True, False, False, "harness_sign_in"),
        (True, True, True, False, "not_owned"),
        (True, True, True, True, None),
    ],
    ids=["preview-off", "not-a-crew-key", "harness-signs-in", "server-signs-in", "connect"],
)
def test_connect_block_follows_the_one_rule(
    monkeypatch: pytest.MonkeyPatch,
    enabled: bool,
    custody: bool,
    manages: bool,
    owns: bool,
    block: str | None,
) -> None:
    monkeypatch.setattr(crew_oauth, "enabled", lambda: enabled)
    monkeypatch.setattr(crew_oauth, "custody_on", lambda _s: custody)
    monkeypatch.setattr(crew_oauth, "manages", lambda _s: manages)
    monkeypatch.setattr(crew_oauth, "owns", lambda _s: owns)
    assert grants.connect_block(SLUG) == block


def test_each_step_names_the_connection_and_the_harness() -> None:
    assert grants.connect_blocked_words("harness_sign_in", [SLUG]) == HARNESS
    assert grants.connect_blocked_words("not_owned", [SLUG]) == NOT_OWNED
    assert grants.connect_blocked_words("sign_in_off", [SLUG]) == grants.SIGN_IN_OFF
    assert (
        grants.connect_blocked_words("not_owned", [SLUG, "notion"])
        == "Remove your Atlassian and Notion servers in MCP Servers, then connect."
    )
    for code in ("harness_sign_in", "not_owned"):
        assert grants.CONSENT_REFUSAL_STATUS[f"connection_{code}"] == 409


@pytest.mark.parametrize(
    ("block", "text"), [("not_owned", NOT_OWNED), ("harness_sign_in", HARNESS)]
)
@pytest.mark.usefixtures("home")
def test_the_page_and_the_approval_name_the_step_instead_of_connect(
    tmp_path: Any,
    held: dict[str, Any],
    monkeypatch: pytest.MonkeyPatch,
    block: str,
    text: str,
) -> None:
    _installed(tmp_path)
    held[SLUG] = None
    monkeypatch.setattr(grants, "_owner_block", lambda slug: block if slug == SLUG else None)
    # A refused sign-in is no Reconnect step where Connect cannot serve the server.
    monkeypatch.setattr(grants, "_grant_refused", lambda _slug: True)
    row = _row()
    assert row["connectBlocked"] == {SLUG: block}
    assert row.get("chatHarness") == ("opencode" if block == "harness_sign_in" else None)
    assert row["refused"] == ["notion"] and "crewSignInOff" not in row
    assert row["staged"] == [READ, NOTION]
    result = _approve([READ], {SLUG: "a" * 32})
    assert not result.ok and result.error_code == f"connection_{block}"
    assert result.error == text
    assert _stored() == (frozenset(), {})


@pytest.mark.usefixtures("home")
def test_a_held_sign_in_is_not_blocked(tmp_path: Any, held: dict[str, Any], monkeypatch) -> None:
    # Approving and calling run on the grant Crew holds, whoever signs in for chats.
    _installed(tmp_path)
    monkeypatch.setattr(grants, "_owner_block", lambda _slug: "harness_sign_in")
    row = _row()
    assert row["connectBlocked"] == {"notion": "harness_sign_in"}
    assert _approve([READ], {SLUG: "a" * 32}).ok


@pytest.mark.parametrize(
    ("state", "text"),
    [
        ("not_owned", NOT_OWNED),
        ("harness_sign_in", HARNESS),
        ("sign_in_off", grants.SIGN_IN_OFF),
        ("unavailable", "Crew does not hold the sign-in for this Connection."),
    ],
)
@pytest.mark.usefixtures("approved")
@pytest.mark.asyncio
async def test_a_call_names_the_same_step(
    mcp: tuple[FakeMcp, FakeSeams], state: str, text: str  # noqa: F811
) -> None:
    fake, seams = mcp
    seams.state = state
    with pytest.raises(calls.ConnectionCallError) as err:
        await _call()
    assert (err.value.status, err.value.code, err.value.message) == (
        409,
        "connection_unavailable",
        text,
    )
    assert fake.seen == [] and seams.tokens == []


@pytest.mark.parametrize(
    ("custody", "holds", "block", "state"),
    [
        (True, True, "not_owned", "ok"),
        (True, None, None, "ok"),
        (True, False, None, "sign_in"),
        (True, False, "not_owned", "not_owned"),
        (True, False, "harness_sign_in", "harness_sign_in"),
        (False, True, "sign_in_off", "sign_in_off"),
    ],
)
def test_the_sign_in_state_names_why_connect_cannot(
    monkeypatch: pytest.MonkeyPatch,
    custody: bool,
    holds: bool | None,
    block: str | None,
    state: str,
) -> None:
    monkeypatch.setattr(crew_oauth, "custody_on", lambda _s: custody)
    monkeypatch.setattr(crew_oauth, "holds_grant", lambda _s: holds)
    monkeypatch.setattr(calls, "connect_block", lambda _s: block)
    assert calls._sign_in_state(SLUG) == state


@pytest.mark.parametrize(("block", "state"), [(None, "sign_in"), ("not_owned", "not_owned")])
def test_a_held_sign_in_a_call_found_dead_is_not_renewed_again(
    monkeypatch: pytest.MonkeyPatch, block: str | None, state: str
) -> None:
    from kiro_crew.dashboard import connect_card_raise

    monkeypatch.setattr(crew_oauth, "custody_on", lambda _s: True)
    monkeypatch.setattr(crew_oauth, "holds_grant", lambda _s: True)
    monkeypatch.setattr(calls, "connect_block", lambda _s: block)
    monkeypatch.setattr(connect_card_raise, "grant_needs_auth", lambda s: s == SLUG)
    assert calls._sign_in_state(SLUG) == state


@pytest.mark.usefixtures("approved")
@pytest.mark.asyncio
async def test_a_renewed_sign_in_the_vendor_refuses_names_the_step_where_connect_cannot_serve(
    mcp: tuple[FakeMcp, FakeSeams], monkeypatch: pytest.MonkeyPatch  # noqa: F811
) -> None:
    fake, _seams = mcp
    fake.unauthorized = 2
    monkeypatch.setattr(calls, "connect_block", lambda _s: "not_owned")
    with pytest.raises(calls.ConnectionCallError) as err:
        await _call()
    assert (err.value.code, err.value.message) == ("connection_unavailable", NOT_OWNED)


@pytest.mark.asyncio
async def test_the_dropped_sign_in_keeps_connect_where_connect_serves(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def refuse(_slug: str, *, refused: str | None = None) -> Any:
        raise crew_oauth.CrewOAuthError("needs_auth")

    async def note(_slug: str, _revision: str | None) -> None:
        return None

    monkeypatch.setattr(crew_oauth, "usable_grant", refuse)
    monkeypatch.setattr(calls, "_note_dead", note)
    for block, code in (
        ("harness_sign_in", "connection_unavailable"),
        (None, "connection_sign_in_required"),
    ):
        monkeypatch.setattr(calls, "connect_block", lambda _s, b=block: b)
        with pytest.raises(calls.ConnectionCallError) as err:
            await calls._access_token(SLUG, None)
        assert err.value.code == code
    assert err.value.message == f"Not connected. {calls.SIGN_IN_HINT}"


@pytest.mark.parametrize(
    ("blocks", "step", "words"),
    [
        (
            {SLUG: "not_owned", "notion": "harness_sign_in"},
            "harness_sign_in",
            "Apps can't use Notion with OpenCode yet. "
            "Remove your Atlassian server in MCP Servers, then connect.",
        ),
        (
            {SLUG: "not_owned", "notion": "not_owned"},
            "not_owned",
            "Remove your Atlassian and Notion servers in MCP Servers, then connect.",
        ),
        ({SLUG: "not_owned", "notion": None}, "connect", None),
    ],
    ids=["mixed-steps", "one-step", "one-connectable"],
)
@pytest.mark.usefixtures("home")
def test_an_update_names_connect_only_where_connect_serves_one(
    tmp_path: Any,
    held: dict[str, Any],
    monkeypatch: pytest.MonkeyPatch,
    blocks: dict[str, str | None],
    step: str,
    words: str | None,
) -> None:
    _installed(tmp_path)
    held[SLUG] = None
    monkeypatch.setattr(grants, "_owner_block", lambda slug: blocks.get(slug))
    manifest = {"permissions": {"connectionCalls": {SLUG: ["getJiraIssue"], "notion": ["search"]}}}
    widening = {grants.GRANT_FAMILY: [READ, NOTION]}
    assert grants.update_step("jira-board", manifest, widening) == step
    assert grants.update_blocked_words("jira-board", manifest, widening) == words


def test_an_unread_server_list_keeps_connect(monkeypatch: pytest.MonkeyPatch) -> None:
    def boom(_slug: str) -> bool:
        raise OSError("config unreadable")

    monkeypatch.setattr(crew_oauth, "custody_on", lambda _s: True)
    monkeypatch.setattr(crew_oauth, "manages", lambda _s: True)
    monkeypatch.setattr(crew_oauth, "owns", boom)
    assert grants._owner_block(SLUG) is None


def test_removing_the_owners_same_named_server_lets_connect_serve(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # The not_owned step says to remove that server: with it gone, Connect serves the slug.
    from kiro_crew import mcp_discovery
    from kiro_crew.mcp_discovery_server_info import McpServerInfo

    monkeypatch.setattr(crew_oauth, "custody_on", lambda _s: True)
    monkeypatch.setattr(crew_oauth, "manages", lambda _s: True)
    own = McpServerInfo(
        name=SLUG, url="https://mcp.atlassian.com/v2/mcp", headers={"Authorization": "x"}
    )
    monkeypatch.setattr(mcp_discovery, "list_servers", lambda: [own])
    assert grants._owner_block(SLUG) == "not_owned"
    monkeypatch.setattr(mcp_discovery, "list_servers", lambda: [])
    assert grants._owner_block(SLUG) is None


@pytest.mark.parametrize("loaded", [None, ""])
def test_the_harness_named_is_kas_when_the_config_names_none(
    monkeypatch: pytest.MonkeyPatch,
    loaded: str | None,
) -> None:
    monkeypatch.setattr(crew_oauth, "_chat_backend", lambda: loaded)
    assert grants.chat_harness() == "kas"
    assert grants.connect_blocked_words("harness_sign_in", [SLUG]) == (
        "Apps can't use Atlassian with Kiro Agent yet."
    )
