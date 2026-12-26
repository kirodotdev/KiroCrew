"""Story mcp-oauth-no-secrets-shown, for an AI tester. It has no gate, so it only reports. ../../README.md says how to read it.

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
        yours (your test provider). For the after-failed-sign-ins variant use a local test sign-in
        server beside it instead (127.0.0.1, with a consent page that has Approve and Deny). Never
        give the agent a user name, password or code.
        """,
        """
        When a sign-in page opens, the operator signs in as a test user, or presses Approve or Deny
        on the local consent page as the step says. The agent never types a user name, password or
        code.
        """,
    ],
    also={"tier": "nightly"},
)
@linux_mac_and_windows
@agentic.budget(minutes=30)
@agentic.variant(
    "after-failed-sign-ins",
    change="""
        With the local test sign-in server as the only provider: in step 1, deny the first sign-in
        (the set-up presses Deny on its consent page), let the second time out by leaving its page
        open for 11 minutes, then sign in with the third (the set-up presses Approve) and use echo.
        Then search as in steps 2 to 4: an error path must not log a code, a state value or a token
        either.
    """,
)
@agentic.variant(
    "after-a-refresh",
    change="""
        Add the server with the id of a client of the test provider whose access tokens last 5
        minutes, sign in, leave the chat idle for 6 minutes and ask for whoami again before the
        search, so the logs hold a refresh too. A refresh must not log the old or the new token.
    """,
)
def test_mcp_oauth_no_secrets_shown(tester):
    """No MCP sign-in token, code or client secret shows up on a page, in a chat or in a log

    As someone who signs in to MCP servers from my crew, I want no token, sign-in code or client
    secret to appear on any page, in a chat, in a log or in anything I can share, so that a
    screenshot or a shared log never gives my access away.
    """
    tester.play("""
        In Connections → MCP Servers add the test MCP server under the name oauth-watch. In a chat
        ask "Use the oauth-watch server's whoami tool.", finish the sign-in it offers, then ask for
        its echo tool with the text "watch".
    """)
    tester.play("""
        Open every page that shows this server or its sign-in - the chat with any sign-in card and
        its details, Connections → MCP Servers and the server's details, Settings → Connections, and
        the dashboard's logs or diagnostics page if it has one.
    """)
    tester.play("""
        In a terminal, look at the crew's own log files that its docs or the dashboard name, and at
        any diagnostics or support bundle the dashboard offers. Search them for what a token or a
        code looks like - a long value of three dot-separated parts that starts with eyJ, or code=,
        state=, access_token=, refresh_token=, id_token= or client_secret= with a value after it.
    """)
    tester.play("""
        Copy the chat's text, and any shareable link or export the dashboard offers for it, and look
        at what they hold.
    """)

    tester.check("""
        No page, chat, log, bundle or shareable text holds an access token, refresh token, ID token,
        authorization code, PKCE verifier or client secret (rubric M8).
    """)
    tester.check("""
        A log line about the sign-in says what happened (started, signed in, refreshed, failed)
        without a token or code value.
    """)
    tester.check("The server's details show at most its client id and scopes, never a secret.")

    tester.look_for("""
        Each hit by where it was (the page, or the file and line number) and its kind (token, code,
        state, secret), never the value itself.
    """)
    tester.look_for("""
        Whether a value is partly masked (its first or last characters shown), and where.
    """)
