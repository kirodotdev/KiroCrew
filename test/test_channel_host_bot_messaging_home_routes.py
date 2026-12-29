"""The Crew API's routes for a Bot's home channel: who reaches it, and as whom.

Split from ``test_channel_host_bot_messaging.py`` (its ``client`` fixture: the routes
over a stubbed bot messaging server).
"""

from __future__ import annotations

from typing import Any

import pytest
from test_channel_host_bot_messaging import OWNER_ID, client  # noqa: F401 - ``client`` is a fixture


@pytest.mark.asyncio
async def test_a_teammate_reaches_a_bots_home_channel_as_themselves_and_no_channel(
    client: Any, monkeypatch: pytest.MonkeyPatch  # noqa: F811
) -> None:
    async def teammate_passes(request: Any, operation: str) -> None:
        return None  # the owner gate admits a Shared Crew teammate

    monkeypatch.setattr(
        "kiro_crew.dashboard.crew_api_owner.require_owner_dashboard_request", teammate_passes
    )
    client.who["user"] = "U_TEAMMATE"
    client.chat.home = True
    r = await client.put("/v1/crew/bot-messaging/bots/momo/home")
    assert r.status == 200
    conv = await r.json()
    assert (conv["id"], conv["homeOf"], conv["working"]) == ("home-momo", "momo", True)
    [(_tool, opened)] = [c for c in client.chat.calls if c[0] == "open_home"]
    [person] = opened["people"]
    assert person["member"].startswith("p-") and opened["bot"] == "momo"
    # The lists show a teammate the home channels only.
    listed = await (await client.get("/v1/crew/bot-messaging/conversations")).json()
    assert [c["id"] for c in listed] == ["home-momo"]
    assert listed[0]["names"]["p-joe"] == "Joe"
    # The pickers take the people an ordinary channel may take: no home-only teammate.
    users = await (await client.get("/v1/crew/bot-messaging/users")).json()
    assert users["me"] == person["member"] and "p-joe" not in users["users"]
    client.chat.calls.clear()
    home = "/v1/crew/bot-messaging/conversations/home-momo"
    assert (await client.post(home + "/messages", json={"text": "hey"})).status == 201
    posted = [a for t, a in client.chat.calls if t in ("expect_owner_post", "post_as_person")]
    assert posted == [
        {"conversation": "home-momo", "text": "hey", "person": person["member"]},
        {"person": person["member"], "conversation": "home-momo", "text": "hey"},
    ]
    # A channel stays the owner's.
    for method, path in (
        ("GET", "/v1/crew/bot-messaging/conversations/launch/messages"),
        ("POST", "/v1/crew/bot-messaging/conversations/launch/messages"),
        ("DELETE", "/v1/crew/bot-messaging/conversations/home-momo/members/momo"),
        ("POST", "/v1/crew/bot-messaging/channels"),
    ):
        r = await client.request(method, path, json={"text": "x"})
        assert (r.status, (await r.json())["error"]["code"]) == (403, "owner_only"), path
    # Not even the owner takes a home channel's Bot or people out.
    client.who["user"] = OWNER_ID
    assert (await client.delete(home + "/members/momo")).status == 400
    assert "remove_member" not in [t for t, _a in client.chat.calls]


@pytest.mark.asyncio
async def test_a_home_channel_nobody_opened_is_not_made_by_a_read(
    client: Any,  # noqa: F811
) -> None:
    client.chat.no_home = True
    r = await client.get("/v1/crew/bot-messaging/conversations/home-momo/messages")
    assert (r.status, (await r.json())["error"]["code"]) == (404, "not_found")
    assert [a for t, a in client.chat.calls if t == "open_home"] == [
        {"bot": "momo", "people": [{"member": "owner", "name": ""}], "create": False}
    ]


@pytest.mark.asyncio
async def test_a_channel_that_only_carries_the_prefix_stays_the_owner_s(
    client: Any, monkeypatch: pytest.MonkeyPatch  # noqa: F811
) -> None:
    from kiro_crew.channel_host.mcp_http import ChannelServerError

    calls = client.chat.call

    async def legacy(tool: str, args: dict[str, Any]) -> dict[str, Any]:
        if tool == "open_home" and args["bot"] == "-review":
            raise ChannelServerError("bot must be 1-80 letters, digits, '.', '_' or '-'")
        if tool == "open_home":
            # An ordinary channel made before home channels: no stored ``home_of``.
            raise ChannelServerError("home-momo is not momo's home channel")
        return await calls(tool, args)

    monkeypatch.setattr(client.chat, "call", legacy)
    url = "/v1/crew/bot-messaging/conversations/home-momo/messages"
    # A name whose rest is no Bot id at all is no home channel either.
    odd = "/v1/crew/bot-messaging/conversations/home--review/messages"
    assert (await client.get(odd)).status == 200
    # The owner reads and posts it as the ordinary channel it is.
    assert (await client.get(url)).status == 200
    assert (await client.post(url, json={"text": "hi"})).status == 201
    [posted] = [a for t, a in client.chat.calls if t == "expect_owner_post"]
    assert "person" not in posted  # the owner's, with no home author
    # A teammate is refused it, as any other channel.

    async def teammate_passes(request: Any, operation: str) -> None:
        return None

    monkeypatch.setattr(
        "kiro_crew.dashboard.crew_api_owner.require_owner_dashboard_request", teammate_passes
    )
    client.who["user"] = "U_TEAMMATE"
    r = await client.get(url)
    assert (r.status, (await r.json())["error"]["code"]) == (403, "owner_only")


def test_a_bot_whose_chat_cannot_resolve_reads_idle(monkeypatch: pytest.MonkeyPatch) -> None:
    from types import SimpleNamespace

    from kiro_crew.channel_host import bot_messaging
    from kiro_crew.dashboard import crew_api_bot_messaging

    monkeypatch.setattr(bot_messaging, "bots_of", lambda cfg: {"momo": "Momo", "rusty": "Rusty"})
    monkeypatch.setattr("kiro_crew.config.loader.KiroCrewConfig.load", lambda: SimpleNamespace())

    def chat_of(cfg: Any, name: str) -> str:
        if name == "Momo":
            raise LookupError("no memory store 'gone'")  # an undeclared store, say
        return "dashboard:member-rusty"

    monkeypatch.setattr(bot_messaging, "_bot_chat_session", chat_of)
    busy = SimpleNamespace(turn_running=True)
    state = SimpleNamespace(get_slot=lambda key: busy if key == "member-rusty" else None)
    request = SimpleNamespace(app={"state": state})
    # One Bot that cannot resolve does not break the list: it reads idle.
    assert crew_api_bot_messaging._working(request, ["momo", "rusty"]) == {
        "momo": False,
        "rusty": True,
    }


@pytest.mark.asyncio
async def test_a_bot_with_an_undeclared_memory_store_gets_no_home(
    client: Any, monkeypatch: pytest.MonkeyPatch  # noqa: F811
) -> None:
    from kiro_crew.memory_stores import UnknownMemoryStore

    async def no_store(slug: str, name: str) -> None:
        raise UnknownMemoryStore("gone")

    monkeypatch.setattr(client.chat, "ensure_bot", no_store)
    r = await client.put("/v1/crew/bot-messaging/bots/momo/home")
    assert (r.status, (await r.json())["error"]["code"]) == (503, "instance_unavailable")
    assert "open_home" not in [t for t, _a in client.chat.calls]


@pytest.mark.asyncio
async def test_a_home_post_is_refused_while_a_granted_server_takes_the_name(
    client: Any, monkeypatch: pytest.MonkeyPatch  # noqa: F811
) -> None:
    # The Bot's chat keeps an outside server granted as ``bot-messaging``, so the
    # home channel's own tools are not there: a reply would go to that server.
    from kiro_crew.channel_host import boot, bot_messaging

    monkeypatch.setattr(boot, "host_grants", {"Momo": {"bot-messaging": {"command": "x"}}})
    client.chat.home = True
    home = "/v1/crew/bot-messaging/conversations/home-momo/messages"
    r = await client.post(home, json={"text": "hey"})
    body = await r.json()
    assert (r.status, body["error"]["message"]) == (400, bot_messaging.HOME_NAME_TAKEN)
    # The name can come from the connection's channel type, not its server name, so
    # the line names the connection, never a server to rename.
    assert "connection" in bot_messaging.HOME_NAME_TAKEN
    assert "rename" not in bot_messaging.HOME_NAME_TAKEN.lower()
    assert "post_as_person" not in [t for t, _a in client.chat.calls]
    # Another Bot's grant under the name changes nothing here.
    monkeypatch.setattr(boot, "host_grants", {"Rusty": {"bot-messaging": {"command": "x"}}})
    assert (await client.post(home, json={"text": "hey"})).status == 201
