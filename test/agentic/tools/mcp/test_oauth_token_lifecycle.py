"""Story mcp-oauth-token-lifecycle, for an AI tester. It has no gate, so it only reports. ../../README.md says how to read it.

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
        yours (your test provider); also give the agent the id of a client whose access tokens last
        5 minutes and whose refresh tokens last 60. Never give the agent a user name, password or
        code.
        """,
        """
        When the test provider's sign-in page opens, the operator signs in as a test user. The agent
        never types a user name, password or code.
        """,
        """
        When a step asks, switch the test server's mode (expire, revoke, insufficient_scope, normal)
        and record each switch. The agent never changes the mode itself.
        """,
    ],
    also={"tier": "nightly"},
)
@linux_mac_and_windows
@agentic.budget(minutes=40)
@agentic.variant(
    "kiro-cli-engine",
    change="""
        Set agent.acp_backend to kiro, so the kiro-cli engine holds the tokens and refreshes them
        itself, and play steps 1 to 4 again. An expired token must be refreshed with no prompt, and
        a revoked one must ask again in plain words, as on the default engine.
    """,
    preconditions={"kiro_cli": "signed-in"},
)
@agentic.variant(
    "refresh-also-expired",
    change="""
        Sign in with the short client's id, then leave the crew idle for 65 minutes, past the
        60-minute refresh token, and ask for whoami. The chat must say the sign-in has to be done
        again and offer it in one step, and whoami must answer after it.
    """,
    also={"tier": "manual"},
)
def test_mcp_oauth_token_lifecycle(tester):
    """My MCP sign-in is refreshed when it expires, and a revoked or too-narrow one asks me again in
    plain words

    As someone who signed in to an MCP server once, I want an expired token refreshed without asking
    me, and a revoked or too-narrow sign-in to ask me again with the reason, so that a tool never
    just stops working.
    """
    tester.play("""
        In Connections → MCP Servers add the test MCP server as a remote server under the name
        oauth-short, with that client's id and no secret. In a chat ask "Use the oauth-short
        server's whoami tool." and finish the sign-in it offers.
    """)
    tester.play("""
        Ask the set-up to switch the test server to expire (every token issued so far reads as
        expired; a refresh still works). Ask for whoami again.
    """)
    tester.play("""
        Leave the chat idle for 6 minutes, past the 5-minute access token, then ask for whoami
        again.
    """)
    tester.play("""
        Ask the set-up to switch to revoke (every token issued so far is refused, and so is its
        refresh). Ask for whoami again. Sign in again when asked, and ask once more.
    """)
    tester.play("""
        Ask the set-up to switch to insufficient_scope (a tool call needs a permission the sign-in
        did not give). Ask the agent to use the echo tool with the text "scope check". Then ask the
        set-up to switch back to normal and ask for echo again.
    """)
    tester.play("After each step, look at the server's row in Connections → MCP Servers.")

    tester.check("""
        A token that can be refreshed is refreshed without asking - whoami answers in steps 2 and 3
        with no sign-in banner, no card and no error.
    """)
    tester.check("""
        A revoked sign-in says the sign-in is no longer valid and offers to sign in again, in plain
        words (rubric M1, M2), not a bare 401; signing in again makes whoami answer.
    """)
    tester.check("""
        A call that needs more permission says the server needs a permission the sign-in did not
        give and offers to sign in again for it; it never loops between the sign-in and the same
        error.
    """)
    tester.check("""
        The server's row follows what happened (signed in, needs sign-in) and is never shown as an
        error for a token that was refreshed (rubric M7).
    """)
    tester.check("Back in normal mode the tools work with no restart (rubric M6).")

    tester.look_for("""
        Whether a refresh shows anything to the user, and how long a call waits while it refreshes.
    """)
    tester.look_for("""
        What the row and the chat say in each mode, in their own words (with no token or code in the
        report).
    """)
    tester.look_for("""
        Any OAuth token, code or client secret shown on a page or in a log (as
        mcp-oauth-no-secrets-shown checks). Report where, never the value.
    """)
