"""Story connections-oauth-sign-in-remote-and-failures, for an AI tester. It has no gate, so it only reports. ../../README.md says how to read it.

A program made this file. Edit it here when it is wrong: the program stops at a file that somebody
changed, and the change goes into its source first.
"""

from kiroagentic import agentic


@agentic.story(
    priority="P1",
    sign_in="idc",
    operator_steps=[
        """
        Before the story, start a small MCP server of your own on the dev box (it listens on the
        box's 127.0.0.1 only) and give the agent its address. It signs in through an OAuth provider
        of yours (your test provider) that is on no list of known providers; a second, local sign-in
        server on the box's 127.0.0.1 runs beside it. Never give the agent a user name, password or
        code.
        """,
        """
        When the test provider's sign-in page opens in the laptop's browser, the operator signs in
        as a test user. The agent never types a user name, password or code.
        """,
        "Block and restore the dev box's name lookup (DNS) when the step says so.",
    ],
    known_issues="#4796 #23839 #2426 #2422 #14583 #9148 #12972 #17633",
    also={"placement": "remote-ssh"},
)
@agentic.machines("remote-linux-ssh", "laptop-macos")
@agentic.budget(minutes=50)
@agentic.variant(
    "client-id-secret-github-asana",
    change="""
        Use a provider that refuses dynamic client registration (GitHub or Asana). Create a test
        OAuth app at that provider, and in the card's client fields enter its client id and client
        secret, then press Connect and approve. The card must end on "Connected" and the provider's
        tools must work in a chat. (Use only a disposable test app and test account.)
    """,
    machines=["macos-arm64", "ubuntu-24.04-desktop"],
    known_issues="#9992",
)
@agentic.variant(
    "wakatime-bearer-key",
    change="""
        Use a WakaTime test account whose key was created after 2026-11-01 (the new keys). Connect
        WakaTime on its card. The connection must use the OAuth bearer mode, not the older key mode,
        and when the agent uses a tool, a heartbeat must show up in the WakaTime dashboard for that
        tool call.
    """,
    machines=["macos-arm64", "ubuntu-24.04-desktop"],
    known_issues="#19810 #13177",
)
@agentic.variant(
    "kas-pre-registered-caveat",
    change="""
        Run chats on the KAS engine. Open the card of a pre-registered OAuth provider (for example
        Google). The card must show the KAS caveat next to Connect, or on the connected row once
        connected, in plain words that say what is different for KAS chats.
    """,
    machines=["macos-arm64", "ubuntu-24.04-desktop"],
    known_issues="#28782",
)
@agentic.variant(
    "kas-atlassian-sign-in",
    change="""
        With Atlassian connected, start a chat on the KAS engine and type "jira" once. Atlassian
        sign-in must start in the chat, and the Atlassian card must say how KAS chats sign in (so
        the user is not surprised that the sign-in shows up in the chat and not on the card).
    """,
    machines=["macos-arm64", "ubuntu-24.04-desktop"],
    known_issues="#30823",
)
def test_connections_oauth_sign_in_remote_and_failures(tester):
    """I sign in to an OAuth service from a crew on another machine, and the failures tell me what
    to do

    As someone whose crew runs on a dev box and who reaches it from my laptop, I want OAuth sign-ins
    to work from there, survive a closed chat or a restart, and say exactly what went wrong when the
    network or the allow-list stops them, so that I can connect my tools without guessing.
    """
    tester.play("""
        Before the story, install and start Kiro Crew on the dev box over SSH and open its dashboard
        from the laptop through the SSH tunnel (so the browser is on the laptop and the gateway is
        on the box). Add the test MCP server on the box as a remote MCP server (it needs OAuth
        sign-in), and use the real backend.
    """)
    tester.play("""
        In a chat on the box ask the agent to use the test server's whoami tool. When the chat shows
        a sign-in banner, open its link in the laptop's browser, where the operator signs in on the
        test provider's page. The browser ends on a page that cannot be reached (its address points
        to the laptop itself). Copy that full address and paste it into the banner's paste box.
    """)
    tester.play("""
        Now ask the agent to use a service that also has a card on the Connections page (for example
        Atlassian, not yet connected). Look at the chat and at the Connections card for the sign-in
        offers.
    """)
    tester.play("""
        Press Connect on a Connections card and, while it is minting the approval, close the chat
        tab. Reopen the dashboard and look at the card.
    """)
    tester.play("""
        Start a new sign-in, restart the gateway on the box (`kirocrew restart`), then paste the
        callback address from the earlier approval into the banner or card.
    """)
    tester.play("""
        Ask the operator to block the box's name lookup, press Connect on a card, read the message,
        and then restore the lookup. Also try it with the provider's address blackholed so the
        request times out.
    """)
    tester.play("""
        Add the test server again under another name. Its OAuth address is on the test provider's
        host, which is not in the allowed list (oauth_endpoints.json). Press Connect and read the
        card. Then add it with the local test sign-in server, whose OAuth address is on 127.0.0.1,
        and read that hint.
    """)

    tester.check("""
        On a remote crew, the chat banner offers to paste the callback address back, pasting it
        completes the sign-in, and the gateway log records the outcome of the relay.
    """)
    tester.check("""
        A provider that has a Connections card gets one sign-in offer on the card and no second
        banner in the chat.
    """)
    tester.check("""
        Closing the chat while the approval is being minted does not cancel it, and the card can
        still be completed after the chat is reopened.
    """)
    tester.check("""
        Pasting a callback after the gateway restarted says the approval expired and to start a new
        one, and not a generic relay failure.
    """)
    tester.check("""
        A name-lookup failure or timeout says the provider is unreachable, not that it rejected the
        request.
    """)
    tester.check("""
        A host that is not allowed shows a card that names the host and path to add to
        oauth_endpoints.json, and the loopback rejection hint does not point to that file.
    """)

    tester.look_for("""
        Whether the pasted address is trimmed of spaces and quotes, and what happens if the user
        pastes only the code part.
    """)
    tester.look_for("""
        How long the card says it is waiting when the banner's paste box is used first.
    """)
    tester.look_for("Whether the relay outcome in the gateway log leaves out the token itself.")
    tester.look_for("""
        The callback address is reported by its shape only (its parameter names), never with its
        code.
    """)
    tester.look_for("""
        Any OAuth token, code or client secret shown on a page or in a log (as
        mcp-oauth-no-secrets-shown checks). Report where, never the value.
    """)
