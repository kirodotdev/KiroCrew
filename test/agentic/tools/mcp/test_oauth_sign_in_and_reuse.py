"""Story mcp-oauth-sign-in-and-reuse, for an AI tester. It has no gate, so it only reports. ../../README.md says how to read it.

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
        127.0.0.1 only) and give the agent its address. It signs in through an OAuth provider of
        yours (your test provider). Never give the agent a user name, password or code.
        """,
        """
        When the test provider's sign-in page opens, the operator signs in as a test user. The agent
        never types a user name, password or code.
        """,
    ],
    also={"tier": "nightly"},
)
@linux_mac_and_windows
@agentic.budget(minutes=30)
@agentic.variant(
    "kiro-cli-engine",
    change="""
        Set agent.acp_backend to kiro, so the kiro-cli engine runs the sign-in itself, and play the
        story again. The sign-in must still be one clickable step, and a new chat and a restarted
        crew must reuse it with no new sign-in.
    """,
    preconditions={"kiro_cli": "signed-in"},
)
@agentic.variant(
    "two-servers-one-provider",
    change="""
        Add the test server a second time under the name oauth-test-2 and use whoami through each.
        Each server either signs in once of its own or says it reuses the first sign-in; neither
        fails with a 401 or asks twice for the same server.
    """,
)
def test_mcp_oauth_sign_in_and_reuse(tester):
    """I sign in once to an MCP server that needs OAuth, and every chat and a restarted crew reuse
    it

    As someone adding an MCP server that needs me to sign in, I want one clear sign-in that my
    chats, new sessions and a restarted crew all reuse, so that I sign in once and the server's
    tools just work.
    """
    tester.play("""
        Open the dashboard. In Connections → MCP Servers add the test MCP server by its address as a
        remote server with no client id, under the name oauth-test, and save it.
    """)
    tester.play("""
        Start a new chat and ask "Use the oauth-test server's whoami tool and tell me who I am
        signed in as." When the chat shows a sign-in banner or an Authorize card, open it, wait
        while the test provider's page is signed in, and wait for the chat to go on.
    """)
    tester.play("Read the answer, then look at the server's row in Connections → MCP Servers.")
    tester.play("Start a second chat and ask for whoami again.")
    tester.play("""
        Restart the crew (from the dashboard if it offers a restart, else `kirocrew restart` in a
        terminal), open a new chat and ask for whoami again.
    """)
    tester.play("""
        Ask the agent to use the oauth-test server's echo tool with the text "hello from a new
        session".
    """)

    tester.check("""
        The chat offers the sign-in as one clickable step (a banner or an Authorize card) with a
        complete link before any tool call fails, and the link opens the test provider's sign-in
        page.
    """)
    tester.check("""
        After the sign-in the chat goes on by itself, and whoami answers with a user name, the test
        user's.
    """)
    tester.check("""
        The server's row says it is signed in or connected, not an error, and shows no token.
    """)
    tester.check("""
        The second chat, and a new chat after the restart, use the tool with no new sign-in.
    """)
    tester.check("""
        echo returns the text, and no step shows a bare 401, a raw error or a stack (rubric M1, M4).
    """)

    tester.look_for("""
        How long the sign-in took from the click to the chat going on, and whether a progress
        indicator showed.
    """)
    tester.look_for("""
        Whether the banner or card says which server and which provider asked for the sign-in.
    """)
    tester.look_for("""
        Any OAuth token, code or client secret shown on a page or in a log (as
        mcp-oauth-no-secrets-shown checks). Report where, never the value.
    """)
