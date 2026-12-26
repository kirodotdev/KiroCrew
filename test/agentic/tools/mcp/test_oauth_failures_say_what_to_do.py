"""Story mcp-oauth-failures-say-what-to-do, for an AI tester. It has no gate, so it only reports. ../../README.md says how to read it.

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
        127.0.0.1 only) and give the agent its address. Each play uses one sign-in provider. For the
        story and its consent-window-ends and no-dynamic-registration variants it is a local test
        sign-in server beside it (127.0.0.1, with a consent page that has Approve and Deny). For the
        wrong-redirect and unlisted-provider variants it is an OAuth provider of yours (your test
        provider); for wrong-redirect also give the client id of a client whose one allowed callback
        is an unrelated address. Never give the agent a user name, password or code.
        """,
        """
        When a sign-in page opens, the operator signs in as a test user, and presses Approve or Deny
        on the local consent page as the step says. The agent never types a user name, password or
        code.
        """,
        """
        When a step asks, switch the test server's mode (down, normal) and record each switch. The
        agent never changes the mode itself.
        """,
    ],
    also={"tier": "nightly"},
)
@linux_mac_and_windows
@agentic.budget(minutes=40)
@agentic.variant(
    "consent-window-ends",
    change="""
        Start the oauth-local sign-in and leave its consent page open for 11 minutes (the crew waits
        10), then press Approve. The chat must say the sign-in timed out and to connect again, and a
        new sign-in must work.
    """,
)
@agentic.variant(
    "no-dynamic-registration",
    change="""
        Use the local test sign-in server in its no-dcr mode (its metadata offers no client
        registration), and add the server with no client id. The crew must say the server needs a
        client id and where to enter it, not fail with a generic error.
    """,
)
@agentic.variant(
    "wrong-redirect",
    change="""
        With the test provider as the only provider, and instead of the steps above, add the test
        server under the name oauth-wrong-redirect with the wrong-redirect client's id, start its
        sign-in, and read the provider's page and then the chat. It must end with a message that the
        sign-in could not finish and what to check (the client id and its allowed callback address),
        not only a timeout after 10 minutes (rubric M3).
    """,
)
@agentic.variant(
    "unlisted-provider",
    change="""
        With the test provider as the only provider, and instead of the steps above, add the test
        server, whose provider's host is on no list of known providers (oauth_endpoints.json), and
        start the sign-in. The card must read "Not verified", name the host, and say how to allow
        it; it must not read as a 401 or a crash.
    """,
)
def test_mcp_oauth_failures_say_what_to_do(tester):
    """When an MCP sign-in fails, the message says what went wrong and what to do next

    As someone signing in to an MCP server, I want a refused, broken or timed-out sign-in to say
    what happened and what to do next, so that I can fix it myself instead of guessing.
    """
    tester.play("""
        In Connections → MCP Servers add the test MCP server under the name oauth-local, with the
        local test sign-in server as its provider. In a chat ask "Use the oauth-local server's
        whoami tool." When its consent page opens, the set-up presses Deny. Read the chat and the
        server's row.
    """)
    tester.play("Ask again, and this time the set-up presses Approve. Read the answer.")
    tester.play("""
        Ask the set-up to switch the test server to down (it closes every connection). Ask for
        whoami and read the chat and the server's row. Then ask the set-up to switch back to normal
        and ask once more.
    """)
    tester.play("""
        For oauth-local, start two sign-ins one after the other, then finish the first one's page.
        Read the chat.
    """)

    tester.check("""
        A denied consent says the sign-in was refused at the provider and offers to try again
        (rubric M1, M2); it is not shown as a crash or a bare 401.
    """)
    tester.check("An approved retry signs in, and whoami answers.")
    tester.check("""
        A server that is down says the server could not be reached, not that the user must sign in
        (rubric M3), and it recovers in place once the server is back (rubric M6).
    """)
    tester.check("""
        An old sign-in link says it is not the current one, and only the newest banner stays.
    """)

    tester.look_for("""
        Each failure message in its own words, and how long the user waited before seeing it.
    """)
    tester.look_for("""
        Whether the server's row and the chat say the same thing about the same failure.
    """)
    tester.look_for("""
        Any OAuth token, code or client secret shown on a page or in a log (as
        mcp-oauth-no-secrets-shown checks). Report where, never the value.
    """)
