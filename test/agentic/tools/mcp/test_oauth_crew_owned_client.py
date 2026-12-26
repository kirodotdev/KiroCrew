"""Story mcp-oauth-crew-owned-client, for an AI tester. It has no gate, so it only reports. ../../README.md says how to read it.

A program made this file. Edit it here when it is wrong: the program stops at a file that somebody
changed, and the change goes into its source first.
"""

from kiroagentic import agentic

from ...presets import linux_mac_and_windows


@agentic.story(
    priority="P1",
    sign_in="idc",
    operator_steps=[
        """
        Before the story, start a small MCP server of your own on this machine (it listens on
        127.0.0.1 only, on plain http), and give the agent its address and the client id of a public
        client (no secret) of its OAuth provider, your test provider. Never give the agent a user
        name, password or code.
        """,
        """
        When the test provider's sign-in page opens, the operator signs in as a test user. The agent
        never types a user name, password or code.
        """,
    ],
    also={"tier": "nightly"},
)
@linux_mac_and_windows
@agentic.budget(minutes=25)
@agentic.variant(
    "kiro-cli-engine",
    change="""
        Turn the preview on and set agent.acp_backend to kiro. The preview never serves the kiro-cli
        engine: the dashboard must say so where the preview is turned on or on the server's row, and
        the engine's own sign-in must run when whoami is asked for.
    """,
    preconditions={"kiro_cli": "signed-in"},
)
def test_mcp_oauth_crew_owned_client(tester):
    """Kiro Crew's own MCP sign-in says clearly when it cannot sign in to a server on this machine

    As someone trying the preview "MCP sign-in by Kiro Crew" with an MCP server that runs on my own
    machine, I want a clear message that says why it cannot sign in to that server and what I can do
    instead, so that I am never left with a server that silently does not connect.
    """
    tester.play("""
        In Settings turn on the preview "MCP sign-in by Kiro Crew", and check that chats run on an
        engine it serves (not kiro-cli).
    """)
    tester.play("""
        In Connections → MCP Servers add the test MCP server under the name oauth-local-crew with no
        client id. Press its Sign in (or Connect), choosing Kiro Crew's sign-in if the row offers a
        choice, and read the row and any message.
    """)
    tester.play("""
        In a chat ask "Use the oauth-local-crew server's whoami tool." and read the chat.
    """)
    tester.play("""
        Add the test server again under the name oauth-local-client-id, with the public client's id
        and no secret. Press its Sign in and read the row.
    """)
    tester.play("""
        Do the next step the message gives (for example the engine's own sign-in, or turning the
        preview off for this server), and ask for whoami again.
    """)

    tester.check("""
        The sign-in stops at once with a message, in the user's words, that says this server's
        address cannot be used for Kiro Crew's sign-in (it needs an https address) (rubric M1, M3).
        It is not a bare "discovery failed", an HTTP code or a stack (rubric M4).
    """)
    tester.check("""
        The message says what to do next, and that next step exists on this screen or in Settings
        (rubric M2, M5).
    """)
    tester.check("""
        With a client id given, the message is the same clear one, not another raw error.
    """)
    tester.check("""
        The chat does not hang or loop on the sign-in; it says the server needs a sign-in that could
        not be done.
    """)
    tester.check("""
        Doing the next step the message gives either works or says plainly why not (rubric M6).
    """)

    tester.look_for("""
        Whether the row first shows that the server needs a sign-in and then refuses it, and how the
        two read side by side.
    """)
    tester.look_for("How long it took from the click to the message.")
    tester.look_for("""
        Any OAuth token, code or client secret shown on a page or in a log (as
        mcp-oauth-no-secrets-shown checks). Report where, never the value.
    """)
